import asyncio
import json
import time

import pytest

from app.core import security
from app.core.store import Store, redact


def test_password_hash_roundtrip_and_salting():
    h1, h2 = security.hash_password("s3cret"), security.hash_password("s3cret")
    assert h1 != h2                                   # unique salts
    assert security.verify_password("s3cret", h1)
    assert not security.verify_password("wrong", h1)
    assert not security.verify_password("x", "garbage")


def test_token_roundtrip_and_tamper_detection():
    token = security.create_token("alice", "buyer")
    assert security.decode_token(token)["sub"] == "alice"

    head, payload, sig = token.split(".")
    forged = security._b64(json.dumps({"sub": "alice", "role": "admin", "exp": time.time() + 999}).encode())
    with pytest.raises(security.TokenError):
        security.decode_token(f"{head}.{forged}.{sig}")


def test_expired_and_alg_none_tokens_rejected():
    with pytest.raises(security.TokenError):
        security.decode_token(security.create_token("a", "viewer", expires_minutes=-1))

    none_header = security._b64(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    body = security._b64(json.dumps({"sub": "a", "role": "admin", "exp": time.time() + 999}).encode())
    with pytest.raises(security.TokenError):
        security.decode_token(f"{none_header}.{body}.")


def test_role_permissions():
    assert security.has_permission("viewer", security.READ)
    assert not security.has_permission("viewer", security.ANALYTICS)
    assert security.has_permission("buyer", security.PROPOSE_PURCHASING)
    assert security.has_permission("buyer", security.PROPOSE_INVENTORY)
    assert not security.has_permission("buyer", security.APPROVE_INVENTORY)
    assert not security.has_permission("buyer", security.PROPOSE_SALES)
    assert security.has_permission("sales", security.APPROVE_SALES) and not security.has_permission("sales", security.APPROVE_FINANCE)
    assert security.has_permission("accountant", security.APPROVE_FINANCE)
    assert all(security.has_permission("admin", p) for p in security.ALL_APPROVE)
    assert security.has_permission("admin", security.AUDIT_VIEW)
    assert not security.has_permission("ghost", security.READ)
    assert security.has_permission("viewer", None)


def test_redact_masks_secrets_recursively():
    out = redact({"user": "a", "Password": "p", "nested": [{"api_key": "k", "ok": 1}]})
    assert out == {"user": "a", "Password": "***", "nested": [{"api_key": "***", "ok": 1}]}


def test_store_users_conversations_audit():
    async def run():
        s = Store(":memory:")
        assert await s.user_count() == 0
        await s.create_user("bob", "hash", "analyst")
        assert (await s.get_user("bob"))["role"] == "analyst"

        cid = await s.create_conversation("bob", "hello")
        await s.add_message(cid, "user", "hi")
        await s.add_message(cid, "assistant", "yo", {"agent": "query"})
        msgs = await s.get_messages(cid)
        assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["meta"]["agent"] == "query"

        await s.audit("bob", "login", detail={"password": "x"})
        rows = await s.get_audit(username="bob")
        assert rows[0]["detail"]["password"] == "***"

    asyncio.run(run())


def test_proposal_claim_is_atomic():
    async def run():
        s = Store(":memory:")
        pid = await s.create_proposal("purchase_order", "bob", {"a": 1}, {"ok": True}, "because")
        first = await s.claim_proposal(pid, "approved", "carol")
        second = await s.claim_proposal(pid, "approved", "dave")
        assert first is True and second is False
        assert (await s.get_proposal(pid))["decided_by"] == "carol"

    asyncio.run(run())
