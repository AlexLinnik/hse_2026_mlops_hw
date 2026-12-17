import os, json, asyncpg
from contextlib import asynccontextmanager
from datetime import datetime, timezone

_pool: asyncpg.Pool | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS dialogs (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS messages (
    id          BIGSERIAL PRIMARY KEY,
    dialog_id   TEXT NOT NULL REFERENCES dialogs(id) ON DELETE CASCADE,
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL,               -- user | assistant | tool
    content     TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'completed',  -- completed | aborted
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_messages_dialog ON messages(dialog_id, id);

CREATE TABLE IF NOT EXISTS requests (
    id              TEXT PRIMARY KEY,
    dialog_id       TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    state           TEXT NOT NULL,           -- running | completed | cancelled | failed | limit_reached
    config_version  TEXT NOT NULL,
    idempotency_key TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_requests_idem
    ON requests(user_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS proposals (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    payload_json  JSONB NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending',   -- pending | confirmed | used | cancelled
    ticket_id     TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_proposals_user ON proposals(user_id);

CREATE TABLE IF NOT EXISTS memory_facts (
    id          UUID PRIMARY KEY,
    user_id     TEXT NOT NULL,
    memory_key  TEXT NOT NULL,
    version     INT NOT NULL DEFAULT 1,
    content     TEXT NOT NULL,
    embedding_id TEXT,
    deleted_at  TIMESTAMPTZ,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_memory_user_key
    ON memory_facts(user_id, memory_key)
    WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS documents (
    document_id  TEXT NOT NULL,
    version      INT NOT NULL,
    title        TEXT,
    scope        TEXT NOT NULL,
    tenant_id    TEXT,
    status       TEXT NOT NULL,
    source_kind  TEXT,
    text         TEXT NOT NULL,
    is_active    BOOLEAN NOT NULL DEFAULT false,
    PRIMARY KEY (document_id, version)
);

CREATE TABLE IF NOT EXISTS idempotency (
    user_id       TEXT NOT NULL,
    key           TEXT NOT NULL,
    request_hash  TEXT NOT NULL,
    response_json JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, key)
);
"""

async def init_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=os.environ["PG_URL"],
            min_size=1,
            max_size=int(os.environ.get("PG_POOL_MAX", "10")),
            command_timeout=30,
        )
    return _pool

async def close_pool():
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None

async def init_schema():
    pool = await init_pool()
    async with pool.acquire() as con:
        await con.execute(SCHEMA)

# --- хелперы ---
async def fetch(query: str, *args):
    pool = await init_pool()
    async with pool.acquire() as con:
        return await con.fetch(query, *args)

async def fetchrow(query: str, *args):
    pool = await init_pool()
    async with pool.acquire() as con:
        return await con.fetchrow(query, *args)

async def fetchval(query: str, *args):
    pool = await init_pool()
    async with pool.acquire() as con:
        return await con.fetchval(query, *args)

async def execute(query: str, *args):
    pool = await init_pool()
    async with pool.acquire() as con:
        return await con.execute(query, *args)

@asynccontextmanager
async def advisory_lock(dialog_id: str, timeout_ms: int = 5000):
    """Последовательная обработка запросов одного диалога (раздел 4)."""
    pool = await init_pool()
    async with pool.acquire() as con:
        await con.execute(f"SET lock_timeout = '{timeout_ms}ms'")
        try:
            await con.execute("SELECT pg_advisory_lock(hashtext($1))", dialog_id)
        except asyncpg.LockNotAvailableError:
            raise RuntimeError(f"dialog {dialog_id} busy")
        try:
            yield con
        finally:
            await con.execute("SELECT pg_advisory_unlock(hashtext($1))", dialog_id)
