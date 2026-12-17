import os, json, uuid, asyncio, hashlib
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import config
from app import db, agent, memory, tools
from app.auth import get_ctx

@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_schema()
    yield
    await db.close_pool()

app = FastAPI(lifespan=lifespan)

def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

@app.get("/health")
async def health():
    try:
        await db.fetchval("SELECT 1")
        db_ok = True
    except Exception as e:
        db_ok = False
    return {"ok": True, "db": db_ok, "config": config()["config_name"],
            "config_hash": config()["config_hash"]}

class ChatIn(BaseModel):
    message: str
    session: str = "default"
    idempotency_key: str | None = None

@app.post("/chat")
async def chat(payload: ChatIn, request: Request, ctx: dict = Depends(get_ctx)):
    dialog_id = f"{ctx['user_id']}:{payload.session}"
    req_id = str(uuid.uuid4())
    cfg = config()

    # 1) идемпотентность пользовательского запроса
    if payload.idempotency_key:
        req_hash = hashlib.sha256(payload.message.encode()).hexdigest()
        prev = await db.fetchrow(
            "SELECT id, response_json FROM idempotency WHERE user_id=$1 AND key=$2",
            ctx["user_id"], payload.idempotency_key)
        if prev:
            if prev["response_json"] is None:
                raise HTTPException(409, "idempotency key in progress")
            # TODO: вернуть сохранённый ответ; для простоты — 409 с указанием
            raise HTTPException(409, f"duplicate request: {prev['id']}")

    # 2) зарегистрировать запрос
    await db.execute(
        "INSERT INTO dialogs(id, user_id) VALUES($1,$2) ON CONFLICT DO NOTHING",
        dialog_id, ctx["user_id"])
    await db.execute("""
      INSERT INTO requests(id, dialog_id, user_id, state, config_version, idempotency_key)
      VALUES($1,$2,$3,'running',$4,$5)
    """, req_id, dialog_id, ctx["user_id"], cfg["config_hash"], payload.idempotency_key)

    # 3) сохранить сообщение пользователя
    await db.execute(
        "INSERT INTO messages(dialog_id, user_id, role, content, state) VALUES($1,$2,'user',$3,'completed')",
        dialog_id, ctx["user_id"], payload.message)

    async def stream():
        cancelled = False
        try:
            async def emit(event: str, data: dict):
                nonlocal cancelled
                if cancelled:
                    return
                # пробрасываем события клиенту
                # (в SSE-генераторе нельзя yield из emit — буферизуем через очередь)
                await queue.put((event, data))

            queue: asyncio.Queue = asyncio.Queue()
            task = asyncio.create_task(
                _run_agent_safe(ctx, dialog_id, payload.message,
                                payload.idempotency_key, emit, req_id, queue))
            try:
                while True:
                    if await request.is_disconnected():
                        cancelled = True
                        task.cancel()
                        break
                    try:
                        ev, data = await asyncio.wait_for(queue.get(), timeout=0.2)
                    except asyncio.TimeoutError:
                        if task.done():
                            break
                        continue
                    yield _sse(ev, data)
                    if ev == "done":
                        break
            finally:
                if not task.done():
                    cancelled = True
                    task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        except asyncio.CancelledError:
            # клиент разорвал соединение
            await db.execute("UPDATE requests SET state='cancelled', finished_at=now() WHERE id=$1", req_id)
            raise

    return StreamingResponse(stream(), media_type="text/event-stream")

async def _run_agent_safe(ctx, dialog_id, message, idempotency_key, emit, req_id, queue):
    try:
        # политика одного диалога: advisory lock (последовательная обработка)
        async with db.advisory_lock(dialog_id, timeout_ms=5000):
            res = await agent.run_agent(ctx, dialog_id, message, idempotency_key, emit)
        # сохранить финальный ответ
        if res.get("text"):
            await db.execute(
                "INSERT INTO messages(dialog_id, user_id, role, content, state) VALUES($1,$2,'assistant',$3,$4)",
                dialog_id, ctx["user_id"], res["text"],
                "completed" if res["state"] == "completed" else res["state"])
        await db.execute(
            "UPDATE requests SET state=$1, finished_at=now() WHERE id=$2",
            res["state"], req_id)
        await queue.put(("done", {"state": res["state"],
                                  "sources": res.get("sources", []),
                                  "proposal": res.get("proposal")}))
    except asyncio.CancelledError:
        await db.execute(
            "UPDATE requests SET state='cancelled', finished_at=now() WHERE id=$1", req_id)
        await queue.put(("done", {"state": "cancelled"}))
        raise
    except RuntimeError as e:
        # advisory_lock timeout → 409 через SSE
        await db.execute(
            "UPDATE requests SET state='failed', finished_at=now() WHERE id=$1", req_id)
        await queue.put(("error", {"reason": "dialog_busy", "detail": str(e)}))
        await queue.put(("done", {"state": "failed"}))
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        print("AGENT ERROR:", tb, flush=True)
        await db.execute(
            "UPDATE requests SET state='failed', finished_at=now() WHERE id=$1", req_id)
        await queue.put(("error", {"reason": "internal", "detail": tb[-500:]}))
        await queue.put(("done", {"state": "failed"}))

# ---------- память ----------

class MemoryIn(BaseModel):
    memory_key: str
    value: str

@app.post("/memory")
async def save_memory(payload: MemoryIn, ctx: dict = Depends(get_ctx)):
    r = await memory.save_fact(ctx["user_id"], payload.memory_key, payload.value)
    return {"ok": True, **r}

class MemoryPatch(BaseModel):
    value: str

@app.patch("/memory/{memory_key}")
async def update_memory(memory_key: str, payload: MemoryPatch, ctx: dict = Depends(get_ctx)):
    r = await memory.update_fact(ctx["user_id"], memory_key, payload.value)
    return {"ok": True, **r}

@app.delete("/memory/{memory_key}")
async def delete_memory(memory_key: str, ctx: dict = Depends(get_ctx)):
    r = await memory.delete_fact(ctx["user_id"], memory_key)
    return {"ok": True, **r}

# ---------- подтверждение обращения ----------

class ConfirmIn(BaseModel):
    proposal_id: str
    service_id: str
    subject: str
    description: str
    priority: str = "P3"

@app.post("/requests/{request_id}/confirm")
async def confirm(request_id: str, payload: ConfirmIn, ctx: dict = Depends(get_ctx)):
    # 1) проверить proposal: владелец + содержимое
    prop = await db.fetchrow("SELECT * FROM proposals WHERE id=$1", payload.proposal_id)
    if not prop:
        raise HTTPException(404, "proposal not found")
    if prop["user_id"] != ctx["user_id"]:
        raise HTTPException(403, "proposal belongs to another user")
    if prop["status"] != "pending":
        raise HTTPException(409, f"proposal status={prop['status']}")
    payload_json = json.loads(prop["payload_json"])
    chash_now = hashlib.sha256("|".join([
        payload.service_id, payload.subject, payload.description, payload.priority
    ]).encode()).hexdigest()
    if chash_now != prop["content_hash"]:
        raise HTTPException(409, "proposal content changed; new confirmation required")

    # 2) идемпотентный вызов domain_api (Idempotency-Key = proposal_id)
    result = await tools.execute("create_ticket", {
        "proposal_id": payload.proposal_id,
        "service_id": payload.service_id,
        "subject": payload.subject,
        "description": payload.description,
        "priority": payload.priority,
    }, ctx)
    if "error" in result:
        raise HTTPException(502, f"domain_api: {result['error']}")

    # 3) обновить proposal
    await db.execute(
        "UPDATE proposals SET status='used', ticket_id=$1 WHERE id=$2",
        result["ticket_id"], payload.proposal_id)
    return {"ok": True, "ticket": result}

@app.get("/requests/{request_id}")
async def get_request(request_id: str, ctx: dict = Depends(get_ctx)):
    row = await db.fetchrow(
        "SELECT * FROM requests WHERE id=$1 AND user_id=$2", request_id, ctx["user_id"])
    if not row:
        raise HTTPException(404, "request not found")
    return dict(row)
