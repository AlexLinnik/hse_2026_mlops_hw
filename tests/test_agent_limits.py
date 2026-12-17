import pytest, uuid
from unittest.mock import patch
from app import agent, db

@pytest.mark.asyncio
async def test_limit_same_tool_repeat(db_ready, mock_embed):
    """Модель повторяет один и тот же tool_call → должен сработать same_tool_repeat."""
    user = f"u-{uuid.uuid4()}"
    dialog = f"d-{uuid.uuid4()}"
    await db.execute("INSERT INTO dialogs(id, user_id) VALUES($1,$2)", dialog, user)

    async def fake_chat(messages, tools, cfg, emit):
        # всегда возвращаем один и тот же tool_call
        return {
            "text": "", "tool_calls": [{"id": "c1", "name": "get_account", "args": {}}],
            "usage": {"input": 10, "output": 5}, "ttft_ms": 1.0, "duration_ms": 2.0,
            "cost": {"usd": 0.0, "currency": "USD"}, "model": "fake", "state": "completed",
        }

    ctx = {"user_id": user, "tenant_id": "aurora", "role": "user", "token": "tok-alice"}
    events = []
    async def emit(ev, data): events.append((ev, data))

    with patch("app.llm_client.chat_stream", side_effect=fake_chat):
        res = await agent.run_agent(ctx, dialog, "тест", None, emit)

    assert res["state"] == "limit_reached"
    assert res["reason"] == "same_tool_repeat"
    assert sum(1 for e, _ in events if e == "tool_result") >= 2
