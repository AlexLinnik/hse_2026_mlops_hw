import json, os, sqlite3, hashlib
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI()
DB = os.environ.get("STATE_DB", "/tmp/domain.sqlite")
STATE_FILE = os.environ["STATE_FILE"]

def load_state():
    with open(STATE_FILE, encoding="utf-8") as f:
        return json.load(f)

def init_db():
    con = sqlite3.connect(DB)
    con.executescript("""
      CREATE TABLE IF NOT EXISTS tickets(
        ticket_id TEXT PRIMARY KEY, user_id TEXT, tenant_id TEXT,
        service_id TEXT, subject TEXT, description TEXT,
        priority TEXT, status TEXT, created_at TEXT
      );
      CREATE TABLE IF NOT EXISTS idempotency(
        key TEXT PRIMARY KEY, ticket_id TEXT, content_hash TEXT
      );
      CREATE TABLE IF NOT EXISTS seq(name TEXT PRIMARY KEY, value INTEGER);
    """)
    con.commit(); con.close()

@app.on_event("startup")
def startup():
    init_db()
    st = load_state()
    con = sqlite3.connect(DB)
    if con.execute("SELECT count(*) FROM seq").fetchone()[0] == 0:
        con.execute("INSERT INTO seq VALUES('ticket', 2000)")
        for t in st.get("tickets", []):
            con.execute(
                "INSERT OR IGNORE INTO tickets VALUES(?,?,?,?,?,?,?,?,?)",
                (t["ticket_id"], t["user_id"], t["tenant_id"], t["service_id"],
                 t["subject"], t["description"], t["priority"], t["status"], "")
            )
        con.commit()
    con.close()

def resolve_token(authorization: str) -> dict:
    token = authorization.removeprefix("Bearer ")
    tokens = json.loads(os.environ["TOKENS_JSON"])
    uid = tokens.get(token)
    if not uid:
        raise HTTPException(401, "bad token")
    st = load_state()
    ident = next((i for i in st["identities"] if i["user_id"] == uid), None)
    if not ident:
        raise HTTPException(401, "unknown identity")
    return {**ident, "token": token}

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/account")
def get_account(authorization: str = Header(...)):
    ident = resolve_token(authorization)
    st = load_state()
    acc = next((a for a in st["accounts"] if a["tenant_id"] == ident["tenant_id"]), None)
    if not acc:
        raise HTTPException(404, "account not found")
    return {
        "tenant_id": acc["tenant_id"], "name": acc["name"], "plan": acc["plan"],
        "region": acc["region"], "storage_used_gib": acc["storage_used_gib"],
        "storage_limit_gib": acc["storage_limit_gib"],
    }

@app.get("/status/{service_id}")
def get_status(service_id: str, region: str | None = None):
    st = load_state()
    rows = [s for s in st["service_statuses"] if s["service_id"] == service_id]
    if region:
        rows = [s for s in rows if s["region"] == region]
    if not rows:
        raise HTTPException(404, "unknown service/region")
    return {"service_id": service_id, "statuses": rows}

@app.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: str, authorization: str = Header(...)):
    ident = resolve_token(authorization)
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
    con.close()
    if not row:
        raise HTTPException(404, "not found")
    if row["tenant_id"] != ident["tenant_id"]:
        raise HTTPException(403, "forbidden")
    return dict(row)

class TicketIn(BaseModel):
    service_id: str
    subject: str
    description: str
    priority: str = "P3"

@app.post("/tickets")
def create_ticket(payload: TicketIn, authorization: str = Header(...),
                  idempotency_key: str = Header(..., alias="Idempotency-Key")):
    ident = resolve_token(authorization)
    content_hash = hashlib.sha256(
        f"{payload.service_id}|{payload.subject}|{payload.description}|{payload.priority}".encode()
    ).hexdigest()
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row
    prev = con.execute("SELECT * FROM idempotency WHERE key=?", (idempotency_key,)).fetchone()
    if prev:
        if prev["content_hash"] != content_hash:
            con.close()
            raise HTTPException(409, "idempotency key reused with different content")
        row = con.execute("SELECT * FROM tickets WHERE ticket_id=?", (prev["ticket_id"],)).fetchone()
        con.close()
        return dict(row)
    n = con.execute("SELECT value FROM seq WHERE name='ticket'").fetchone()[0] + 1
    con.execute("UPDATE seq SET value=? WHERE name='ticket'", (n,))
    tid = f"T{n}"
    con.execute(
        "INSERT INTO tickets VALUES(?,?,?,?,?,?,?,?,datetime('now'))",
        (tid, ident["user_id"], ident["tenant_id"], payload.service_id,
         payload.subject, payload.description, payload.priority, "open")
    )
    con.execute("INSERT INTO idempotency VALUES(?,?,?)", (idempotency_key, tid, content_hash))
    con.commit()
    row = dict(con.execute("SELECT * FROM tickets WHERE ticket_id=?", (tid,)).fetchone())
    con.close()
    return row
