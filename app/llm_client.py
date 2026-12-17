import os, json, time, asyncio, random
import httpx
from app.config import config

def _pricing(cfg) -> dict:
    p = cfg["llm"]["pricing"]
    return {
        "input_per_1k": float(p["input_per_1k"]),
        "output_per_1k": float(p["output_per_1k"]),
        "currency": p.get("currency", "USD"),
        "date": p.get("date"),
        "source": p.get("source"),
    }

def estimate_cost(cfg, in_tokens: int, out_tokens: int) -> dict:
    p = _pricing(cfg)
    cost = (in_tokens / 1000.0) * p["input_per_1k"] + (out_tokens / 1000.0) * p["output_per_1k"]
    return {"usd": round(cost, 6), "currency": p["currency"],
            "date": p["date"], "source": p["source"]}

def _headers(cfg) -> dict:
    return {
        "Authorization": f"Bearer {cfg['llm']['api_key']}",
        "Content-Type": "application/json",
    }

class LLMError(Exception):
    def __init__(self, status, message, retryable):
        super().__init__(message)
        self.status = status
        self.retryable = retryable

class StreamHandle:
    """Держит AsyncClient и Response-стрим открытыми до конца чтения."""
    def __init__(self, client: httpx.AsyncClient, resp_ctx):
        self._client = client
        self._resp_ctx = resp_ctx
        self.response = None

    async def __aenter__(self):
        try:
            self.response = await self._resp_ctx.__aenter__()
            return self.response
        except Exception:
            await self._client.aclose()
            raise

    async def __aexit__(self, *exc):
        try:
            await self._resp_ctx.__aexit__(*exc)
        finally:
            await self._client.aclose()

async def _post_with_retry(cfg, url: str, payload: dict, stream: bool):
    max_retries = int(cfg["llm"]["max_retries"])
    per_try_timeout = float(cfg["llm"]["timeout_seconds"])
    deadline = time.monotonic() + per_try_timeout * (max_retries + 1)
    last_err = None

    for attempt in range(max_retries + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        timeout = httpx.Timeout(min(per_try_timeout, remaining))
        client = httpx.AsyncClient(timeout=timeout)
        try:
            if stream:
                # ВАЖНО: не в async with — client должен жить до конца чтения
                ctx = client.stream("POST", url, headers=_headers(cfg), json=payload)
                return StreamHandle(client, ctx)
            r = await client.post(url, headers=_headers(cfg), json=payload)
            if r.status_code in (429, 500, 502, 503, 504):
                await client.aclose()
                raise LLMError(r.status_code, f"http_{r.status_code}", retryable=True)
            if r.status_code >= 400:
                await client.aclose()
                raise LLMError(r.status_code, r.text[:500], retryable=False)
            await client.aclose()
            return r
        except (httpx.TimeoutException, httpx.ConnectError) as e:
            await client.aclose()
            last_err = LLMError(None, f"network: {e.__class__.__name__}", retryable=True)
        except LLMError as e:
            if not e.retryable:
                raise
            last_err = e
        if attempt < max_retries:
            sleep_for = min(2 ** attempt + random.random(), max(0, deadline - time.monotonic()))
            await asyncio.sleep(sleep_for)
    raise last_err or LLMError(None, "deadline exceeded", retryable=True)

async def chat_stream(messages, tools, cfg, emit) -> dict:
    url = cfg["llm"]["base_url"].rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg["llm"]["model"],
        "messages": messages,
        "temperature": cfg["llm"]["temperature"],
        "max_tokens": cfg["llm"]["max_output_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    t0 = time.perf_counter()
    ttft_ms = None
    text_parts = []
    tool_calls = {}
    usage = {"input": 0, "output": 0}
    state = "completed"

    try:
        handle = await _post_with_retry(cfg, url, payload, stream=True)
        async with handle as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise LLMError(resp.status_code, body.decode("utf-8", "ignore")[:500],
                               retryable=resp.status_code in (429, 500, 502, 503, 504))
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    data = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if data.get("usage"):
                    usage["input"] = int(data["usage"].get("prompt_tokens", usage["input"]))
                    usage["output"] = int(data["usage"].get("completion_tokens", usage["output"]))
                choice = (data.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    piece = delta["content"]
                    text_parts.append(piece)
                    if ttft_ms is None and piece.strip():
                        ttft_ms = (time.perf_counter() - t0) * 1000
                    await emit("token", {"text": piece})
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = tool_calls.setdefault(idx, {"id": None, "name": "", "args_str": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["args_str"] += fn["arguments"]
    except LLMError as e:
        return {
            "text": "".join(text_parts), "tool_calls": [], "usage": usage,
            "ttft_ms": ttft_ms, "duration_ms": (time.perf_counter() - t0) * 1000,
            "cost": estimate_cost(cfg, usage["input"], usage["output"]),
            "model": cfg["llm"]["model"], "state": "failed",
            "error": {"status": e.status, "message": str(e), "retryable": e.retryable},
        }

    parsed_tcs = []
    for idx in sorted(tool_calls):
        slot = tool_calls[idx]
        try:
            args = json.loads(slot["args_str"] or "{}")
        except json.JSONDecodeError:
            args = {}
        parsed_tcs.append({"id": slot["id"], "name": slot["name"], "args": args})

    return {
        "text": "".join(text_parts), "tool_calls": parsed_tcs, "usage": usage,
        "ttft_ms": ttft_ms, "duration_ms": (time.perf_counter() - t0) * 1000,
        "cost": estimate_cost(cfg, usage["input"], usage["output"]),
        "model": cfg["llm"]["model"], "state": state,
    }

async def embed(model: str, texts: list[str]) -> list[list[float]]:
    cfg = config()
    url = cfg["llm"]["base_url"].rstrip("/") + "/embeddings"
    r = await _post_with_retry(cfg, url, {"model": model, "input": texts}, stream=False)
    data = r.json()
    return [d["embedding"] for d in data["data"]]
