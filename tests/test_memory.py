import pytest, uuid
from app import db, memory

@pytest.mark.asyncio
async def test_memory_crud_and_isolation(db_ready, mock_embed):
    user = f"u-{uuid.uuid4()}"
    other = f"u-{uuid.uuid4()}"
    # save
    f = await memory.save_fact(user, "k1", "инструкции для Linux")
    assert f["version"] == 1
    # get
    hits = await memory.get_relevant(user, "формат инструкций", k=5)
    assert any(h["memory_key"] == "k1" for h in hits)
    # update
    u = await memory.update_fact(user, "k1", "инструкции для Windows")
    assert u["version"] == 2
    # isolation
    hits_other = await memory.get_relevant(other, "формат инструкций", k=5)
    assert all(h["memory_key"] != "k1" for h in hits_other)
    # delete
    d = await memory.delete_fact(user, "k1")
    assert d["deleted"] is True
    hits_after = await memory.get_relevant(user, "формат инструкций", k=5)
    assert all(h["memory_key"] != "k1" for h in hits_after)
