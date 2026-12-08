"""End-to-end API over real Postgres: JWT -> RLS -> agent gate + audit trail.

Skipped without CRM_TEST_DATABASE_URL / CRM_TEST_APP_DATABASE_URL.
The LLM is monkeypatched (deterministic drafts); everything else is real.
"""
import os
import uuid

import pytest
from fastapi.testclient import TestClient

OWNER_URL = os.environ.get("CRM_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("CRM_TEST_APP_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not OWNER_URL or not APP_URL, reason="set CRM_TEST_DATABASE_URL + CRM_TEST_APP_DATABASE_URL"
)


@pytest.fixture()
def client(monkeypatch):
    from fin_crm.config import get_settings
    from fin_crm.db import reset_engine
    from fin_crm.migrate import main as run_migrations

    monkeypatch.setenv("CRM_DATABASE_URL", OWNER_URL)
    monkeypatch.setenv("CRM_APP_DATABASE_URL", APP_URL)
    monkeypatch.setenv("CRM_JWT_SECRET", "e2e-test-secret-e2e-test-secret-0123456789")
    get_settings.cache_clear()
    reset_engine()
    run_migrations()
    from fin_crm.main import create_app

    yield TestClient(create_app())
    reset_engine()
    get_settings.cache_clear()


def signup(client, role_payload=None) -> str:
    body = {"email": f"{uuid.uuid4()}@example.com", "password": "correct-horse-9"}
    if role_payload:
        body.update(role_payload)
    resp = client.post("/auth/signup", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


def hdr(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


class TestApiE2E:
    def test_signup_role_escalation_rejected(self, client):
        resp = client.post(
            "/auth/signup",
            json={"email": f"{uuid.uuid4()}@example.com", "password": "correct-horse-9", "role": "admin"},
        )
        assert resp.status_code == 422  # unknown field: role not settable by caller
        import jwt as pyjwt

        from fin_crm.config import get_settings

        claims = pyjwt.decode(signup(client), get_settings().jwt_secret, algorithms=["HS256"])
        assert "role" not in claims  # tokens carry identity only; DB owns the role

    def test_deleted_user_token_rejected_immediately(self, client):
        import jwt as pyjwt
        import psycopg

        token = signup(client)
        assert client.get("/customers", headers=hdr(token)).status_code == 200
        uid = pyjwt.decode(token, options={"verify_signature": False})["sub"]
        with psycopg.connect(OWNER_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM users WHERE id = %s", (uid,))
        assert client.get("/customers", headers=hdr(token)).status_code == 401

    def test_role_demotion_immediate(self, client):
        import jwt as pyjwt
        import psycopg

        # Provision an admin (operator path), then demote in DB: old token must lose admin view.
        token = signup(client)
        uid = pyjwt.decode(token, options={"verify_signature": False})["sub"]
        other = signup(client)
        other_cid = client.post("/customers", headers=hdr(other),
                                json={"name": "Other Client", "email": "o@example.com"}).json()["id"]
        with psycopg.connect(OWNER_URL, autocommit=True) as conn:
            conn.execute("UPDATE users SET role = 'admin' WHERE id = %s", (uid,))
        assert client.get(f"/customers/{other_cid}", headers=hdr(token)).status_code == 200
        with psycopg.connect(OWNER_URL, autocommit=True) as conn:
            conn.execute("UPDATE users SET role = 'agent' WHERE id = %s", (uid,))
        assert client.get(f"/customers/{other_cid}", headers=hdr(token)).status_code == 404

    def test_crud_and_cross_tenant_isolation(self, client):
        alice, bob = signup(client), signup(client)
        created = client.post(
            "/customers", headers=hdr(alice),
            json={"name": "Priya Sharma", "email": "priya@example.com", "attributes": {"sip_amount": 15000}},
        )
        assert created.status_code == 201
        cid = created.json()["id"]

        assert client.get(f"/customers/{cid}", headers=hdr(bob)).status_code == 404
        assert client.patch(f"/customers/{cid}", headers=hdr(bob), json={"status": "churned"}).status_code == 404
        assert client.get("/customers", headers=hdr(bob)).json() == []
        assert len(client.get("/customers", headers=hdr(alice)).json()) == 1

        note = client.post(
            f"/customers/{cid}/interactions", headers=hdr(alice),
            json={"kind": "call", "body": "Discussed SIP top-up for ELSS funds."},
        )
        assert note.status_code == 201
        assert client.get(f"/customers/{cid}/interactions", headers=hdr(bob)).status_code == 404

    def test_attributes_bounds(self, client):
        token = signup(client)
        big = {f"k{i}": "v" for i in range(51)}
        resp = client.post("/customers", headers=hdr(token),
                           json={"name": "X", "email": "x@y.com", "attributes": big})
        assert resp.status_code == 422
        nested = client.post("/customers", headers=hdr(token),
                             json={"name": "X", "email": "x@y.com", "attributes": {"a": {"deep": 1}}})
        assert nested.status_code == 422
        # PATCH path bounded identically to POST
        cid = client.post("/customers", headers=hdr(token),
                          json={"name": "X", "email": "x@y.com"}).json()["id"]
        assert client.patch(f"/customers/{cid}", headers=hdr(token),
                            json={"attributes": big}).status_code == 422
        assert client.patch(f"/customers/{cid}", headers=hdr(token),
                            json={"attributes": {"a": {"deep": 1}}}).status_code == 422

    def test_agent_gate_rejects_hallucination_and_audits(self, client, monkeypatch):
        import psycopg

        from fin_crm import agent

        token = signup(client)
        cid = client.post("/customers", headers=hdr(token),
                          json={"name": "Priya Sharma", "email": "priya@example.com"}).json()["id"]
        client.post(f"/customers/{cid}/interactions", headers=hdr(token),
                    json={"kind": "call", "body": "Discussed SIP top-up for ELSS funds before March."})

        monkeypatch.setattr(
            agent, "call_llm",
            lambda ctx, instr: "Your loan of 500000 rupees at 8.5 percent was approved, credit card ships Tuesday.",
        )
        denied = client.post(f"/agent/customers/{cid}/draft", headers=hdr(token),
                             json={"instruction": "follow up"})
        assert denied.status_code == 200
        body = denied.json()
        assert body["served"] is False and body["draft"] == ""

        monkeypatch.setattr(
            agent, "call_llm",
            lambda ctx, instr: "Hi Priya, following up on the SIP top-up for ELSS funds before March.",
        )
        served = client.post(f"/agent/customers/{cid}/draft", headers=hdr(token),
                             json={"instruction": "follow up"})
        assert served.json()["served"] is True

        with psycopg.connect(OWNER_URL) as conn:
            rows = list(conn.execute(
                "SELECT action, detail FROM audit_log WHERE customer_id = %s ORDER BY created_at", (cid,)
            ))
        assert [r[0] for r in rows] == ["agent.draft.rejected", "agent.draft"]
        # Refused draft retained for the review path; served draft not duplicated into audit.
        assert "500000" in rows[0][1]["draft"]
        assert "draft" not in rows[1][1]