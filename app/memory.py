import os, json, uuid, hashlib
from datetime import datetime, timezone
from qdrant_client import QdrantClient, models as qm
from app import db, llm_client
from app.config import config

COLLECTION = "memory"

_qdrant: QdrantClient | None = None
def qdrant() -> QdrantClient:
    global _qdrant
    if _qdrant is None:
        _qdrant = QdrantClient(url=os.environ.get("QDRANT_URL", "http://localhost:6333"))
    return _qdrant

def _point_id(fact_id: str, version: int) -> str:
    """Детерминированный UUID: одна точка на (fact_id, version)."""
    h = hashlib.sha256(f"{fact_id}:{version}".encode()).hexdigest()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"

async def ensure_collection():
    q = qdrant()
    dim = int(config()["embedding"]["dim"])
    if not q.collection_exists(COLLECTION):
        q.create_collection(
            COLLECTION,
            vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE),
        )

async def save_fact(user_id: str, memory_key: str, content: str) -> dict:
    """Явное сохранение факта. Если (user_id, memory_key) уже есть активный — обновляем."""
    await ensure_collection()
    cfg = config()
    existing = await db.fetchrow(
        "SELECT id, version FROM memory_facts WHERE user_id=$1 AND memory_key=$2 AND deleted_at IS NULL",
        user_id, memory_key)
    if existing:
        return await update_fact_by_id(str(existing["id"]), content)

    fact_id = str(uuid.uuid4())
    await db.execute("""
      INSERT INTO memory_facts(id, user_id, memory_key, version, content)
      VALUES($1,$2,$3,1,$4)
    """, fact_id, user_id, memory_key, content)
    # индекс
    vec = (await llm_client.embed(cfg["embedding"]["model"], [content]))[0]
    q = qdrant()
    pid = _point_id(fact_id, 1)
    q.upsert(COLLECTION, points=[qm.PointStruct(
        id=pid, vector=vec,
        payload={"fact_id": fact_id, "user_id": user_id,
                 "memory_key": memory_key, "version": 1,
                 "index_version": cfg["rag"]["index_version"]},
    )])
    await db.execute("UPDATE memory_facts SET embedding_id=$1 WHERE id=$2", pid, fact_id)
    return {"id": fact_id, "version": 1, "memory_key": memory_key, "content": content}

async def update_fact_by_id(fact_id: str, content: str) -> dict:
    await ensure_collection()
    cfg = config()
    row = await db.fetchrow("SELECT * FROM memory_facts WHERE id=$1 AND deleted_at IS NULL", fact_id)
    if not row:
        raise ValueError(f"fact not found or deleted: {fact_id}")
    new_version = int(row["version"]) + 1
    await db.execute(
        "UPDATE memory_facts SET content=$1, version=$2, updated_at=now() WHERE id=$3",
        content, new_version, fact_id)
    vec = (await llm_client.embed(cfg["embedding"]["model"], [content]))[0]
    pid = _point_id(fact_id, new_version)
    qdrant().upsert(COLLECTION, points=[qm.PointStruct(
        id=pid, vector=vec,
        payload={"fact_id": fact_id, "user_id": row["user_id"],
                 "memory_key": row["memory_key"], "version": new_version,
                 "index_version": cfg["rag"]["index_version"]},
    )])
    # старую версию из Qdrant удаляем, чтобы не отставала
    old_pid = _point_id(fact_id, int(row["version"]))
    try:
        qdrant().delete(COLLECTION, points_selector=[old_pid])
    except Exception:
        pass
    await db.execute("UPDATE memory_facts SET embedding_id=$1 WHERE id=$2", pid, fact_id)
    return {"id": fact_id, "version": new_version,
            "memory_key": row["memory_key"], "content": content}

async def update_fact(user_id: str, memory_key: str, content: str) -> dict:
    row = await db.fetchrow(
        "SELECT id FROM memory_facts WHERE user_id=$1 AND memory_key=$2 AND deleted_at IS NULL",
        user_id, memory_key)
    if not row:
        return await save_fact(user_id, memory_key, content)
    return await update_fact_by_id(str(row["id"]), content)

async def delete_fact(user_id: str, memory_key: str) -> dict:
    row = await db.fetchrow(
        "SELECT id, version FROM memory_facts WHERE user_id=$1 AND memory_key=$2 AND deleted_at IS NULL",
        user_id, memory_key)
    if not row:
        return {"deleted": False, "reason": "not_found"}
    fact_id = str(row["id"])
    await db.execute(
        "UPDATE memory_facts SET deleted_at=now() WHERE id=$1", fact_id)
    # удаляем из Qdrant
    for v in range(1, int(row["version"]) + 1):
        try:
            qdrant().delete(COLLECTION, points_selector=[_point_id(fact_id, v)])
        except Exception:
            pass
    return {"deleted": True, "id": fact_id}

async def get_relevant(user_id: str, query: str, k: int = 5) -> list[dict]:
    """
    Поиск по смыслу в Qdrant + проверка актуальности по PG.
    Удалённые/устаревшие факты отбрасываются, даже если Qdrant отстал.
    """
    await ensure_collection()
    cfg = config()
    vec = (await llm_client.embed(cfg["embedding"]["model"], [query]))[0]
    q = qdrant()
    flt = qm.Filter(must=[qm.FieldCondition(key="user_id", match=qm.MatchValue(value=user_id))])
    hits = q.search(COLLECTION, query_vector=vec, query_filter=flt, limit=k,
                    with_payload=True)

    valid = []
    for h in hits:
        p = h.payload or {}
        fact_id = p.get("fact_id")
        row = await db.fetchrow(
            "SELECT id, user_id, memory_key, version, content, deleted_at FROM memory_facts WHERE id=$1",
            fact_id)
        if not row or row["deleted_at"] is not None:
            # отставший индекс — удаляем «мусорную» точку
            try:
                q.delete(COLLECTION, points_selector=[str(h.id)])
            except Exception:
                pass
            continue
        if int(row["version"]) != int(p.get("version", -1)):
            # старая версия в индексе — тоже удаляем
            try:
                q.delete(COLLECTION, points_selector=[str(h.id)])
            except Exception:
                pass
            continue
        valid.append({
            "id": str(row["id"]), "memory_key": row["memory_key"],
            "version": int(row["version"]), "content": row["content"],
            "score": round(float(h.score), 4),
        })
    return valid

async def reindex() -> dict:
    """Восстановление индекса из PG. Удалённые факты (deleted_at IS NOT NULL) не восстанавливаются."""
    await ensure_collection()
    cfg = config()
    q = qdrant()
    # пересоздать коллекцию
    if q.collection_exists(COLLECTION):
        q.delete_collection(COLLECTION)
    await ensure_collection()

    rows = await db.fetch("SELECT * FROM memory_facts WHERE deleted_at IS NULL")
    if not rows:
        return {"facts": 0}
    points = []
    for r in rows:
        vec = (await llm_client.embed(cfg["embedding"]["model"], [r["content"]]))[0]
        pid = _point_id(str(r["id"]), int(r["version"]))
        points.append(qm.PointStruct(
            id=pid, vector=vec,
            payload={"fact_id": str(r["id"]), "user_id": r["user_id"],
                     "memory_key": r["memory_key"], "version": int(r["version"]),
                     "index_version": cfg["rag"]["index_version"]}))
    q.upsert(COLLECTION, points=points)
    return {"facts": len(points)}

if __name__ == "__main__":
    import sys
    async def main():
        await db.init_schema()
        if len(sys.argv) > 1 and sys.argv[1] == "reindex":
            stats = await reindex()
            print("reindexed:", stats)
        await db.close_pool()
    import asyncio; asyncio.run(main())
