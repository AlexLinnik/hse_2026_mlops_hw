import os, json, httpx

APP = os.environ.get("APP_URL", "http://localhost:8000")
TOKENS = json.loads(os.environ.get(
    "TOKENS_JSON",
    '{"tok-alice":"alice","tok-anton":"anton","tok-olga":"olga","tok-boris":"boris"}'
))

def token_for(user_id: str) -> str:
    for tok, uid in TOKENS.items():
        if uid == user_id:
            return tok
    raise KeyError(f"no token for {user_id}")

async def chat(user_id: str, session: str, text: str, timeout: float = 600.0) -> dict:
    tok = token_for(user_id)
    events, text_parts, tool_calls = [], [], []
    proposal = None
    final_state = None
    final_reason = None
    llm_metrics = []
    sources = []
    async with httpx.AsyncClient(timeout=timeout) as c:
        async with c.stream(
            "POST", f"{APP}/chat",
            headers={"Authorization": f"Bearer {tok}"},
            json={"message": text, "session": session},
        ) as r:
            async for line in r.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                try:
                    data = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                events.append(data)
                if "state" in data:
                    final_state = data["state"]
                    if data.get("reason"):
                        final_reason = data["reason"]
                if "text" in data:
                    text_parts.append(data["text"])
                if "tool" in data:
                    tool_calls.append(data)
                if "proposal_id" in data:
                    proposal = data
                if "sources" in data:
                    sources = data["sources"]
                if "ttft_ms" in data or "usage" in data or "cost" in data:
                    llm_metrics.append(data)
    return {
        "state": final_state,
        "reason": final_reason,
        "text": "".join(text_parts),
        "sources": sources,
        "tool_calls": tool_calls,
        "proposal": proposal,
        "events": events,
        "llm_metrics": llm_metrics,
    }

async def remember(user_id: str, memory_key: str, value: str) -> dict:
    tok = token_for(user_id)
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{APP}/memory",
                         headers={"Authorization": f"Bearer {tok}"},
                         json={"memory_key": memory_key, "value": value})
        return r.json()

async def delete_memory(user_id: str, memory_key: str) -> dict:
    tok = token_for(user_id)
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.delete(f"{APP}/memory/{memory_key}",
                           headers={"Authorization": f"Bearer {tok}"})
        return r.json()

async def confirm(user_id: str, proposal: dict) -> dict:
    tok = token_for(user_id)
    payload = {k: v for k, v in proposal.items() if k != "proposal_id"}
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{APP}/requests/req-1/confirm",
                         headers={"Authorization": f"Bearer {tok}"},
                         json={"proposal_id": proposal["proposal_id"], **payload})
        ctype = r.headers.get("content-type", "")
        body = r.json() if ctype.startswith("application/json") else r.text
        return {"status": r.status_code, "body": body}
