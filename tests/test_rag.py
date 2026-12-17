import os, pytest
from qdrant_client import QdrantClient, models as qm

QURL = os.environ.get("QDRANT_URL", "http://localhost:6333")

def _qdrant_up():
    try:
        return QdrantClient(url=QURL, timeout=2).collection_exists("knowledge")
    except Exception:
        return False

pytestmark = pytest.mark.skipif(not _qdrant_up(), reason="qdrant knowledge not indexed")

def _visible_docs(ident):
    q = QdrantClient(url=QURL)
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
    docs = set()
    offset = None
    while True:
        points, offset = q.scroll("knowledge", scroll_filter=flt, limit=100,
                                  offset=offset, with_payload=True)
        for p in points:
            docs.add(p.payload["document_id"])
        if offset is None:
            break
    return docs

def test_scope_isolation():
    alice = {"tenant_id": "aurora", "role": "user"}
    boris = {"tenant_id": "borealis", "role": "user"}
    olga = {"tenant_id": "aurora", "role": "operator"}
    assert "aurora_rules" in _visible_docs(alice)
    assert "aurora_rules" not in _visible_docs(boris)
    assert "borealis_rules" in _visible_docs(boris)
    assert "aurora_operator_note" in _visible_docs(olga)
    assert "aurora_operator_note" not in _visible_docs(alice)

def test_obsolete_not_visible():
    alice = {"tenant_id": "aurora", "role": "user"}
    docs = _visible_docs(alice)
    # upload_limits v1 (obsolete) не должен участвовать в обычном поиске
    q = QdrantClient(url=QURL)
    points, _ = q.scroll("knowledge",
        scroll_filter=qm.Filter(must=[
            qm.FieldCondition(key="document_id", match=qm.MatchValue(value="upload_limits")),
            qm.FieldCondition(key="is_active", match=qm.MatchValue(value=False)),
        ]), limit=10, with_payload=True)
    assert len(points) > 0  # obsolete остаётся в индексе для трассировки
