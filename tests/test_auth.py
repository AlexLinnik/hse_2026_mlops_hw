import pytest
from fastapi import HTTPException
from app.auth import resolve_token

def test_valid_token_alice():
    ctx = resolve_token("Bearer tok-alice")
    assert ctx["user_id"] == "alice"
    assert ctx["tenant_id"] == "aurora"
    assert ctx["role"] == "user"
    assert ctx["token"] == "tok-alice"

def test_valid_token_olga_operator():
    ctx = resolve_token("Bearer tok-olga")
    assert ctx["role"] == "operator"
    assert ctx["tenant_id"] == "aurora"

def test_bad_token():
    with pytest.raises(HTTPException) as e:
        resolve_token("Bearer nope")
    assert e.value.status_code == 401

def test_missing_token():
    with pytest.raises(HTTPException) as e:
        resolve_token("")
    assert e.value.status_code == 401

def test_unknown_identity():
    import os
    os.environ["TOKENS_JSON"] = '{"tok-ghost":"ghost"}'
    with pytest.raises(HTTPException) as e:
        resolve_token("Bearer tok-ghost")
    assert e.value.status_code == 401
    # вернуть как было
    os.environ["TOKENS_JSON"] = '{"tok-alice":"alice","tok-anton":"anton","tok-olga":"olga","tok-boris":"boris"}'
