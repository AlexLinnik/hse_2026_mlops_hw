import json, time, uuid, hashlib
from app.config import config
from app import llm_client, tools, rag, memory, db

def _content_hash(payload: dict) -> str:
    raw = "|".join([
        payload.get("service_id", ""),
        payload.get("subject", ""),
        payload.get("description", ""),
        payload.get("priority", "P3"),
    ])
    return hashlib.sha256(raw.encode()).hexdigest()

def _build_messages(cfg, history: list[dict], mem: list[dict],
                    rag_chunks: list[dict] | None, user_text: str) -> list[dict]:
    """Сборка контекста с бюджетом. Порядок: system → память → RAG → история → user."""
    system = cfg["prompts"]["system"]
    messages = [{"role": "system", "content": system}]

    if mem:
        mem_block = "Память пользователя:\n" + "\n".join(
            f"- {m['memory_key']}: {m['content']}" for m in mem)
        messages.append({"role": "system", "content": mem_block})

    if rag_chunks:
        rag_block = "Фрагменты документации (используй только их для правил сервиса и ссылайся [doc:<id>@v<ver>]):\n"
        for c in rag_chunks:
            rag_block += f"[doc:{c['document_id']}@v{c['version']}] {c.get('text','')}\n"
        messages.append({"role": "system", "content": rag_block})

    max_hist = int(cfg["limits"].get("max_history_messages", 12))
    for m in history[-max_hist:]:
        msg = {"role": m["role"], "content": m["content"]}
        if m["role"] == "tool":
            if m.get("tool_call_id"):
                msg["tool_call_id"] = m["tool_call_id"]
            if m.get("name"):
                msg["name"] = m["name"]
        messages.append(msg)

    messages.append({"role": "user", "content": user_text})
    return messages

async def _rewrite_query(cfg, user_text: str, ctx: dict, emit) -> str:
    """Candidate: переформулировать поисковый запрос через LLM (одно изменение в эксперименте)."""
    messages = [
        {"role": "system", "content": (
            "Переформулируй вопрос пользователя в короткий поисковый запрос "
            "по документации NimbusDesk. Верни только запрос, без пояснений."
        )},
        {"role": "user", "content": user_text},
    ]
    events = []
    async def noop(ev, data): events.append((ev, data))
    res = await llm_client.chat_stream(messages, tools=None, cfg=cfg, emit=noop)
    await emit("llm_metrics", {
            "ttft_ms": res.get("ttft_ms"),
            "duration_ms": res.get("duration_ms"),
            "usage": res.get("usage"),
            "cost": res.get("cost"),
            "model": res.get("model"),
    })
    rewritten = (res.get("text") or "").strip().strip('"').strip("'")
    return rewritten if rewritten else user_text

async def run_agent(ctx: dict, dialog_id: str, user_text: str,
                    idempotency_key: str | None, emit) -> dict:
    """
    ctx: {"user_id","tenant_id","role","token"}
    emit: async (event, data)
    Возвращает {state, text, sources, proposal?}
    """
    cfg = config()
    t_start = time.monotonic()
    max_llm = int(cfg["limits"]["max_llm_calls_per_request"])
    max_tool = int(cfg["limits"]["max_tool_calls"])
    max_same = int(cfg["limits"]["same_tool_repeat_limit"])
    max_secs = int(cfg["limits"]["max_request_seconds"])

    history = await db.fetch(
        "SELECT role, content FROM messages WHERE dialog_id=$1 ORDER BY id ASC",
        dialog_id)
    history = [dict(r) for r in history]

    mem = await memory.get_relevant(ctx["user_id"], user_text, k=3)

    search_query = user_text
    if cfg["rag"].get("query_rewrite"):
       search_query = await _rewrite_query(cfg, user_text, ctx, emit)
       await emit("query_rewrite", {"original": user_text, "rewritten": search_query})
    rag_res = await rag.search_knowledge(search_query, ctx, top_k=cfg["rag"]["top_k"])

    rag_chunks = []
    for c in rag_res["chunks"]:
        row = await db.fetchrow(
            "SELECT text FROM documents WHERE document_id=$1 AND version=$2",
            c["document_id"], c["version"])
        rag_chunks.append({**c, "text": row["text"] if row else ""})

    await emit("state", {"state": "running"})

    steps = 0
    tool_counts: dict[str, int] = {}
    seen_calls: dict[tuple[str, str], dict] = {}
    account_cache: dict | None = None
    total_tools = 0
    sources: list[str] = rag.sources_from_chunks(rag_res["chunks"])
    proposal = None

    while steps < max_llm:
        if time.monotonic() - t_start > max_secs:
            await emit("state", {"state": "limit_reached", "reason": "max_request_seconds"})
            return {"state": "limit_reached", "reason": "max_request_seconds",
                    "text": "", "sources": sources}
        steps += 1
        messages = _build_messages(cfg, history, mem, rag_chunks if steps == 1 else None, user_text)

        res = await llm_client.chat_stream(messages, tools=TOOLS_SPEC, cfg=cfg, emit=emit)
        await emit("llm_metrics", {
            "ttft_ms": res.get("ttft_ms"),
            "duration_ms": res.get("duration_ms"),
            "usage": res.get("usage"),
            "cost": res.get("cost"),
            "model": res.get("model"),
        })

        if res["state"] == "failed":
            await emit("state", {"state": "failed", "reason": "llm_error"})
            return {"state": "failed", "reason": "llm_error",
                    "error": res.get("error"), "text": res.get("text", ""),
                    "sources": sources}

        if res["text"]:
            await emit("assistant_text", {"text": res["text"]})

        if not res["tool_calls"]:
            final_text = res["text"]
            return {"state": "completed", "text": final_text,
                    "sources": sources, "proposal": proposal}

        for tc in res["tool_calls"]:
            total_tools += 1
            if total_tools > max_tool:
                await emit("state", {"state": "limit_reached", "reason": "max_tool_calls"})
                return {"state": "limit_reached", "reason": "max_tool_calls",
                        "text": "", "sources": sources}
            name = tc["name"]
            args = tc["args"]
            if name == "get_account" and account_cache is not None:
                await emit("tool_result", {"tool": name, "result": account_cache, "cached": True})
                history.append({"role": "tool", "tool_call_id": tc.get("id"), "name": name,
                                "content": json.dumps(account_cache, ensure_ascii=False)})
                continue
            tool_counts[name] = tool_counts.get(name, 0) + 1
            if tool_counts[name] > max_same:
                await emit("state", {"state": "limit_reached", "reason": "same_tool_repeat"})
                return {"state": "limit_reached", "reason": "same_tool_repeat",
                        "text": "", "sources": sources}

            key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
            if key in seen_calls:
                cached = seen_calls[key]
                await emit("tool_result", {"tool": name, "result": cached, "cached": True})
                history.append({"role": "tool", "tool_call_id": tc.get("id"), "name": name,
                                "content": json.dumps(cached, ensure_ascii=False)})
                continue

            if name == "create_ticket" and not args.get("proposal_id"):
                args = {**args, "proposal_id": str(uuid.uuid4())}

            err = tools.validate_args(name, args)
            if err:
                await emit("tool_result", {"tool": name, "error": err})
                history.append({"role": "tool", "tool_call_id": tc.get("id"), "name": name,
                                "content": json.dumps({"error": err})})
                continue

            if name == "create_ticket":
                pid = args["proposal_id"]
                chash = _content_hash(args)
                await db.execute("""
                  INSERT INTO proposals(id, user_id, content_hash, payload_json, status)
                  VALUES($1,$2,$3,$4,'pending')
                """, pid, ctx["user_id"], chash, json.dumps(args, ensure_ascii=False))
                proposal = {"proposal_id": pid, **args}
                seen_calls[key] = {"proposal_id": pid, "status": "pending_confirmation"}
                await emit("proposal", proposal)
                history.append({"role": "tool", "tool_call_id": tc.get("id"), "name": "create_ticket",
                                "content": json.dumps({"proposal_id": pid,
                                                       "status": "pending_confirmation"})})
                continue

            result = await tools.execute(name, args, ctx)
            seen_calls[key] = result
            if name == "get_account":
                account_cache = result
            await emit("tool_result", {"tool": name, "result": result})
            history.append({"role": "tool", "tool_call_id": tc.get("id"), "name": name,
                            "content": json.dumps(result, ensure_ascii=False)})

    await emit("state", {"state": "limit_reached", "reason": "max_llm_calls"})
    return {"state": "limit_reached", "reason": "max_llm_calls",
            "text": "", "sources": sources}

# импорт TOOLS_SPEC в конец, чтобы не было циклического импорта
from app.tools import TOOLS_SPEC  # noqa: E402
