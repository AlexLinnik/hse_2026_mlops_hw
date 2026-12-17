import os, json, asyncio
from app import db, rag
from app.config import config

KNOWLEDGE_PATH = os.environ.get("KNOWLEDGE_PATH", "/data/knowledge.jsonl")

async def seed():
    cfg = config()
    await db.init_schema()

    with open(KNOWLEDGE_PATH, encoding="utf-8") as f:
        docs = [json.loads(l) for l in f if l.strip()]
    print(f"loaded {len(docs)} documents from {KNOWLEDGE_PATH}")

    # 1) PG: идемпотентный upsert
    for d in docs:
        await db.execute("""
          INSERT INTO documents(document_id, version, title, scope, tenant_id,
                                status, source_kind, text, is_active)
          VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)
          ON CONFLICT (document_id, version) DO UPDATE
          SET title=EXCLUDED.title, scope=EXCLUDED.scope,
              tenant_id=EXCLUDED.tenant_id, status=EXCLUDED.status,
              source_kind=EXCLUDED.source_kind, text=EXCLUDED.text,
              is_active=EXCLUDED.is_active
        """, d["document_id"], int(d["version"]), d.get("title"),
             d["scope"], d.get("tenant_id"), d["status"],
             d.get("source_kind"), d["text"],
             d["status"] == "current")

    # 2) Qdrant: идемпотентная индексация (детерминированные UUID)
    stats = await rag.index_documents(docs)

    # 3) сводка
    n_total = await db.fetchval("SELECT count(*) FROM documents")
    n_active = await db.fetchval("SELECT count(*) FROM documents WHERE is_active")
    print(f"pg documents: total={n_total} active={n_active}")
    print(f"qdrant: indexed={stats['indexed']} current={stats['current']} obsolete={stats['obsolete']}")
    print(f"index_version: {cfg['rag']['index_version']}")

if __name__ == "__main__":
    asyncio.run(seed())
