import os, sys, asyncio, hashlib, pytest, pytest_asyncio
from unittest.mock import patch

# пути и env для тестов
os.environ.setdefault("PG_URL", os.environ.get("PG_URL", "postgresql://u:p@localhost:5432/db"))
os.environ.setdefault("CONFIG_DIR", os.environ.get("CONFIG_DIR", "./config"))
os.environ.setdefault("LLM_BASE_URL", "http://localhost:1/v1")
os.environ.setdefault("LLM_API_KEY", "test")
os.environ.setdefault("QDRANT_URL", os.environ.get("QDRANT_URL", "http://localhost:6333"))
os.environ.setdefault("DOMAIN_API_URL", os.environ.get("DOMAIN_API_URL", "http://localhost:8001"))
os.environ.setdefault("TOKENS_JSON", '{"tok-alice":"alice","tok-anton":"anton","tok-olga":"olga","tok-boris":"boris"}')
os.environ.setdefault("STATE_FILE", "./data/service_state.json")

sys.path.insert(0, ".")


@pytest_asyncio.fixture
async def db_ready():
    from app import db
    await db.init_schema()
    yield
    await db.close_pool()

def fake_vec(text: str, dim: int = 768):
    """Детерминированный bag-of-words эмбеддер для тестов."""
    import re
    v = [0.0] * dim
    for w in re.findall(r"\w+", text.lower()):
        idx = int(hashlib.md5(w.encode()).hexdigest(), 16) % dim
        v[idx] += 1.0
    return v

@pytest.fixture
def mock_embed():
    async def _embed(model, texts):
        return [fake_vec(t) for t in texts]
    with patch("app.llm_client.embed", side_effect=_embed):
        yield
