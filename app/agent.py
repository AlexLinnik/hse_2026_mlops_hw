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

    # история — последние N сообщений (без превышения бюджета)
    max_hist = int(cfg["limits"].get("max_history_messages", 12))
    for m in history[-max_hist:]:
        messages.append({"role": m["role"], "content": m["content"]})

    messages.append({"role": "user", "content": user_text})
    return messages

async def _rewrite_query(cfg, user_text: str, ctx: dict) -> str:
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
       search_query = await _rewrite_query(cfg, user_text, ctx)
       await emit("query_rewrite", {"original": user_text, "rewritten": search_query})
    rag_res = await rag.search_knowledge(search_query, ctx, top_k=cfg["rag"]["top_k"])

    rag_chunks = []
    # подтянем текст чанков из Qdrant payload? Пока только метаданные — для промпта нужен текст
    # Для простоты: текст документа берём из PG (documents.text) по (document_id, version)
    for c in rag_res["chunks"]:
        row = await db.fetchrow(
            "SELECT text FROM documents WHERE document_id=$1 AND version=$2",
            c["document_id"], c["version"])
        rag_chunks.append({**c, "text": row["text"] if row else ""})

    await emit("state", {"state": "running"})

    steps = 0
    tool_counts: dict[str, int] = {}
    total_tools = 0
    sources: list[str] = rag.sources_from_chunks(rag_res["chunks"])
    proposal = None

    while steps < max_llm:
        if time.monotonic() - t_start > max_secs:
            return {"state": "limit_reached", "reason": "max_request_seconds",
                    "text": "", "sources": sources}
        steps += 1
        messages = _build_messages(cfg, history, mem, rag_chunks if steps == 1 else None, user_text)

        res = await llm_client.chat_stream(messages, tools=TOOLS_SPEC, cfg=cfg, emit=emit)

        if res["state"] == "failed":
            return {"state": "failed", "reason": "llm_error",
                    "error": res.get("error"), "text": res.get("text", ""),
                    "sources": sources}

        if res["text"]:
            await emit("assistant_text", {"text": res["text"]})

        if not res["tool_calls"]:
            # финальный ответ
            final_text = res["text"]
            return {"state": "completed", "text": final_text,
                    "sources": sources, "proposal": proposal}

        # обработать tool_calls
        for tc in res["tool_calls"]:
            total_tools += 1
            if total_tools > max_tool:
                return {"state": "limit_reached", "reason": "max_tool_calls",
                        "text": "", "sources": sources}
            name = tc["name"]
            args = tc["args"]
            tool_counts[name] = tool_counts.get(name, 0) + 1
            if tool_counts[name] > max_same:
                return {"state": "limit_reached", "reason": "same_tool_repeat",
                        "text": "", "sources": sources}

            err = tools.validate_args(name, args)
            if err:
                await emit("tool_result", {"tool": name, "error": err})
                history.append({"role": "tool", "name": name,
                                "content": json.dumps({"error": err})})
                continue

            if name == "create_ticket":
                # НЕ создаём! Только proposal.
                pid = str(uuid.uuid4())
                chash = _content_hash(args)
                await db.execute("""
                  INSERT INTO proposals(id, user_id, content_hash, payload_json, status)
                  VALUES($1,$2,$3,$4,'pending')
                """, pid, ctx["user_id"], chash, json.dumps(args, ensure_ascii=False))
                proposal = {"proposal_id": pid, **args}
                await emit("proposal", proposal)
                history.append({"role": "tool", "name": "create_ticket",
                                "content": json.dumps({"proposal_id": pid,
                                                       "status": "pending_confirmation"})})
                continue

            result = await tools.execute(name, args, ctx)
            await emit("tool_result", {"tool": name, "result": result})
            history.append({"role": "tool", "name": name,
                            "content": json.dumps(result, ensure_ascii=False)})

    return {"state": "limit_reached", "reason": "max_llm_calls",
            "text": "", "sources": sources}

# импорт TOOLS_SPEC в конец, чтобы не было циклического импорта
from app.tools import TOOLS_SPEC  # noqa: E402
