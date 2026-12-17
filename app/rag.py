import os, json, hashlib
from qdrant_client import QdrantClient, models as qm
from app.config import config
from app import llm_client

_qdrant: QdrantClient | None = None
def qdrant() -> QdrantClient:
    global _qdrant
    if _qdrant is None:
        _qdrant = QdrantClient(url=os.environ.get("QDRANT_URL", "http://localhost:6333"))
    return _qdrant

def chunk_text(text: str, size: int, overlap: int) -> list[dict]:
    words = text.split()
    chunks = []
    i = 0
    while i < len(words):
        part = " ".join(words[i:i + size])
        chunks.append({"chunk_id": f"c{len(chunks)}", "text": part})
        if i + size >= len(words):
            break
        i += size - overlap
    return chunks

def point_id(document_id: str, version: int, chunk_id: str) -> str:
    """Детерминированный UUID из sha256 — Qdrant принимает только uint или UUID."""
    h = hashlib.sha256(f"{document_id}:{version}:{chunk_id}".encode()).hexdigest()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"

async def ensure_collection():
    q = qdrant()
    dim = int(config()["embedding"]["dim"])
    if not q.collection_exists("knowledge"):
        q.create_collection(
            "knowledge",
            vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE),
        )

async def index_documents(docs: list[dict]) -> dict:
    cfg = config()
    await ensure_collection()
    q = qdrant()
    model = cfg["embedding"]["model"]
    size = int(cfg["rag"]["chunk_size"])
    overlap = int(cfg["rag"]["chunk_overlap"])

    all_chunks = []
    for d in docs:
        for c in chunk_text(d["text"], size, overlap):
            all_chunks.append({
                "document_id": d["document_id"],
                "version": int(d["version"]),
                "chunk_id": c["chunk_id"],
                "text": c["text"],
                "scope": d["scope"],
                "tenant_id": d.get("tenant_id"),
                "is_active": d["status"] == "current",
                "index_version": cfg["rag"]["index_version"],
            })

    BATCH = 32
    vectors = []
    for i in range(0, len(all_chunks), BATCH):
        batch = all_chunks[i:i + BATCH]
        vecs = await llm_client.embed(model, [c["text"] for c in batch])
        vectors.extend(vecs)

    points = []
    for c, v in zip(all_chunks, vectors):
        payload = {k: c[k] for k in
                   ("document_id", "version", "chunk_id", "scope",
                    "tenant_id", "is_active", "index_version")}
        points.append(qm.PointStruct(
            id=point_id(c["document_id"], c["version"], c["chunk_id"]),
            vector=v,
            payload=payload,
        ))
    q.upsert("knowledge", points=points)
    return {"indexed": len(points),
            "current": sum(1 for c in all_chunks if c["is_active"]),
            "obsolete": sum(1 for c in all_chunks if not c["is_active"])}

async def search_knowledge(query: str, ident: dict, top_k: int | None = None) -> dict:
    cfg = config()
    top_k = int(top_k or cfg["rag"]["top_k"])
    q = qdrant()

    should = [
        qm.FieldCondition(key="scope", match=qm.MatchValue(value="public")),
        qm.Filter(must=[
            qm.FieldCondition(key="scope", match=qm.MatchValue(value="tenant")),
            qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=ident["tenant_id"])),
        ]),
    ]
    if ident.get("role") == "operator":
        should.append(qm.Filter(must=[
            qm.FieldCondition(key="scope", match=qm.MatchValue(value="operator")),
            qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=ident["tenant_id"])),
        ]))

    flt = qm.Filter(must=[
        qm.FieldCondition(key="is_active", match=qm.MatchValue(value=True)),
        qm.Filter(should=should),
    ])

    vec = (await llm_client.embed(cfg["embedding"]["model"], [query]))[0]
    hits = q.search("knowledge", query_vector=vec, query_filter=flt, limit=top_k,
                    with_payload=True, with_vectors=False)

    chunks = []
    for h in hits:
        p = h.payload or {}
        chunks.append({
            "id": str(h.id),
            "score": round(float(h.score), 4),
            "document_id": p.get("document_id"),
            "version": p.get("version"),
            "chunk_id": p.get("chunk_id"),
            "scope": p.get("scope"),
            "is_active": p.get("is_active"),
        })
    return {
        "chunks": chunks,
        "filters": {
            "is_active": True,
            "tenant_id": ident.get("tenant_id"),
            "role": ident.get("role"),
            "index_version": cfg["rag"]["index_version"],
        },
        "index_version": cfg["rag"]["index_version"],
    }

def sources_from_chunks(chunks: list[dict]) -> list[str]:
    seen = set()
    out = []
    for c in chunks:
        ref = f"doc:{c['document_id']}@v{c['version']}"
        if ref not in seen:
            seen.add(ref)
            out.append(ref)
    return out
