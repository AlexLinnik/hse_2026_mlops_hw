import os, json
from fastapi import Header, HTTPException

def _tokens() -> dict:
    return json.loads(os.environ.get("TOKENS_JSON", "{}"))

def _identities() -> dict:
    path = os.environ.get("STATE_FILE", "/data/service_state.json")
    with open(path, encoding="utf-8") as f:
        st = json.load(f)
    return {i["user_id"]: i for i in st["identities"]}

def resolve_token(authorization: str) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    uid = _tokens().get(token)
    if not uid:
        raise HTTPException(401, "bad token")
    ident = _identities().get(uid)
    if not ident:
        raise HTTPException(401, "unknown identity")
    return {**ident, "token": token}

def get_ctx(authorization: str = Header(...)) -> dict:
    return resolve_token(authorization)
