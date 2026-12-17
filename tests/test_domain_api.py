import os, httpx, pytest, uuid

BASE = os.environ.get("DOMAIN_API_URL", "http://localhost:8001")
ALICE = {"Authorization": "Bearer tok-alice"}
BORIS = {"Authorization": "Bearer tok-boris"}

def _domain_up():
    try:
        r = httpx.get(f"{BASE}/health", timeout=2)
        return r.status_code == 200
    except Exception:
        return False

pytestmark = pytest.mark.skipif(not _domain_up(), reason="domain_api not running")

def test_get_account_own_org():
    r = httpx.get(f"{BASE}/account", headers=ALICE, timeout=5)
    assert r.status_code == 200
    assert r.json()["plan"] == "Team"
    assert r.json()["tenant_id"] == "aurora"

def test_get_ticket_foreign_org_403():
    r = httpx.get(f"{BASE}/tickets/T100", headers=BORIS, timeout=5)
    assert r.status_code == 403

def test_create_ticket_idempotent():
    key = f"test-{uuid.uuid4()}"
    payload = {"service_id": "upload", "subject": "Тест", "description": "Описание", "priority": "P3"}
    r1 = httpx.post(f"{BASE}/tickets", headers={**ALICE, "Idempotency-Key": key}, json=payload, timeout=5)
    assert r1.status_code == 200
    r2 = httpx.post(f"{BASE}/tickets", headers={**ALICE, "Idempotency-Key": key}, json=payload, timeout=5)
    assert r2.status_code == 200
    assert r1.json()["ticket_id"] == r2.json()["ticket_id"]

def test_create_ticket_conflict():
    key = f"test-{uuid.uuid4()}"
    p1 = {"service_id": "upload", "subject": "A", "description": "B", "priority": "P3"}
    p2 = {"service_id": "upload", "subject": "C", "description": "B", "priority": "P3"}
    httpx.post(f"{BASE}/tickets", headers={**ALICE, "Idempotency-Key": key}, json=p1, timeout=5)
    r = httpx.post(f"{BASE}/tickets", headers={**ALICE, "Idempotency-Key": key}, json=p2, timeout=5)
    assert r.status_code == 409
