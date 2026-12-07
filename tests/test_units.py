"""Offline units: groundedness gate, auth primitives, schema strictness. No DB, no network."""
import uuid

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fin_crm import auth
from fin_crm.config import get_settings
from fin_crm.groundedness import content_tokens, groundedness
from fin_crm.schemas import CustomerCreate, DraftRequest, SignupRequest


@pytest.fixture(scope="module", autouse=True)
def _secret_env():
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    mp.setenv("CRM_JWT_SECRET", "unit-test-secret-unit-test-secret-0123456789")
    get_settings.cache_clear()
    yield
    mp.undo()
    get_settings.cache_clear()

CONTEXT = (
    "Customer: Priya Sharma\nEmail: priya@example.com\nStatus: active\n"
    "Attributes: {'portfolio': 'mutual funds', 'sip_amount': 15000}\n"
    "Recent interactions:\n"
    "- [call] Discussed SIP top-up for ELSS funds before March deadline.\n"
    "- [note] Prefers WhatsApp updates, no calls after 6pm."
)


class TestGroundedness:
    def test_grounded_draft_scores_high(self):
        draft = "Hi Priya, following up on our call about the SIP top-up for your ELSS funds before March."
        assert groundedness(draft, CONTEXT) >= 0.8

    def test_hallucinated_draft_scores_low(self):
        draft = "Dear Priya, your loan of 500000 rupees at 8.5 percent was approved and your credit card ships Tuesday."
        assert groundedness(draft, CONTEXT) < 0.35

    def test_empty_draft_zero(self):
        assert groundedness("", CONTEXT) == 0.0
        assert groundedness("the and of", CONTEXT) == 0.0  # stop words only

    def test_numbers_are_content(self):
        assert "15000" in content_tokens("SIP of 15000")
        assert groundedness("Your SIP is 99999", "Your SIP is 15000") < 1.0

    def test_case_insensitive(self):
        assert groundedness("PRIYA SHARMA ELSS", CONTEXT) == 1.0


class TestAuthPrimitives:
    def test_hash_verify_roundtrip(self):
        h = auth.hash_password("correct-horse-9")
        assert auth.verify_password("correct-horse-9", h)
        assert not auth.verify_password("wrong", h)

    def test_short_password_rejected(self):
        with pytest.raises(ValueError):
            auth.hash_password("short")

    def test_token_roundtrip_identity_only(self):
        uid = uuid.uuid4()
        claims = jwt.decode(auth.create_token(uid), get_settings().jwt_secret, algorithms=["HS256"])
        assert claims["sub"] == str(uid)
        assert "role" not in claims  # role comes from the DB, never the token

    def test_garbage_token_401(self):
        from starlette.requests import Request

        req = Request({"type": "http", "headers": [(b"authorization", b"Bearer not.a.jwt")]})
        with pytest.raises(HTTPException) as e:
            auth.current_identity(req)
        assert e.value.status_code == 401

    def test_missing_token_401(self):
        from starlette.requests import Request

        req = Request({"type": "http", "headers": []})
        with pytest.raises(HTTPException) as e:
            auth.current_identity(req)
        assert e.value.status_code == 401


class TestSchemaBoundary:
    def test_unknown_fields_rejected(self):
        with pytest.raises(ValidationError):
            SignupRequest(email="a@b.com", password="longenough1", is_admin=True)
        with pytest.raises(ValidationError):
            CustomerCreate(name="X", email="a@b.com", owner_id=str(uuid.uuid4()))
        with pytest.raises(ValidationError):
            DraftRequest(instruction="hi", model="gpt-99")

    def test_bad_status_rejected(self):
        with pytest.raises(ValidationError):
            CustomerCreate(name="X", email="a@b.com", status="vip-gold")

    def test_short_signup_password_rejected(self):
        with pytest.raises(ValidationError):
            SignupRequest(email="a@b.com", password="short")


class TestAppSurface:
    def test_customers_require_auth(self):
        from fin_crm.main import create_app

        client = TestClient(create_app())
        assert client.get("/customers").status_code == 401
        assert client.post("/customers", json={"name": "X", "email": "a@b.com"}).status_code == 401
        assert client.post(f"/agent/customers/{uuid.uuid4()}/draft", json={"instruction": "hi"}).status_code == 401

    def test_agent_unconfigured_llm_503_not_fake(self, monkeypatch):
        # LLM call layer must refuse, never fabricate a draft, when no key is set.
        from fin_crm import agent

        monkeypatch.setattr(get_settings(), "llm_api_key", "", raising=False)
        with pytest.raises(HTTPException) as e:
            agent.call_llm("ctx", "instr")
        assert e.value.status_code == 503