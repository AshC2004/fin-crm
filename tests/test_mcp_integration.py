"""MCP tools end-to-end: real FastMCP tool functions -> live API -> Postgres.

Same skip contract as the API suite. Proves the agent surface cannot bypass
the controls: cross-tenant 404s, gate refusals, schema bounds — all via MCP tools.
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
def mcp_tools(monkeypatch):
    from fin_crm import mcp_server
    from fin_crm.config import get_settings
    from fin_crm.db import reset_engine
    from fin_crm.main import create_app
    from fin_crm.migrate import main as run_migrations

    monkeypatch.setenv("CRM_DATABASE_URL", OWNER_URL)
    monkeypatch.setenv("CRM_APP_DATABASE_URL", APP_URL)
    monkeypatch.setenv("CRM_JWT_SECRET", "mcp-test-secret-mcp-test-secret-0123456789")
    get_settings.cache_clear()
    reset_engine()
    run_migrations()
    client = TestClient(create_app())

    email = f"{uuid.uuid4()}@example.com"
    resp = client.post("/auth/signup", json={"email": email, "password": "correct-horse-9"})
    assert resp.status_code == 201

    # Route the MCP tool layer's httpx calls into the live ASGI app.
    transport = httpx_inprocess(client)
    monkeypatch.setattr(mcp_server.httpx, "post", transport.post)
    monkeypatch.setattr(mcp_server.httpx, "request", transport.request)
    monkeypatch.setattr(mcp_server, "_EMAIL", email)
    monkeypatch.setattr(mcp_server, "_PASSWORD", "correct-horse-9")
    monkeypatch.setattr(mcp_server, "_token", None)

    yield mcp_server, client
    reset_engine()
    get_settings.cache_clear()


class httpx_inprocess:
    """Adapter: same call shapes as httpx, executed against TestClient."""

    def __init__(self, client):
        self._client = client

    def post(self, url, json=None, timeout=None):
        path = url.split("8000", 1)[-1] if "8000" in url else url
        return self._client.post(path, json=json)

    def request(self, method, url, headers=None, timeout=None, json=None):
        path = url.split("8000", 1)[-1] if "8000" in url else url
        return self._client.request(method, path, headers=headers, json=json)


def tool_fn(mod, name):
    """FastMCP wraps tools; call the underlying function."""
    tool = getattr(mod, name)
    return getattr(tool, "fn", tool)


class TestMcpTools:
    def test_full_agent_workflow(self, mcp_tools):
        mod, _ = mcp_tools
        created = tool_fn(mod, "add_customer")("Priya Sharma", "priya@example.com",
                                              attributes={"sip_amount": 15000})
        cid = created["id"]
        assert [c["id"] for c in tool_fn(mod, "list_customers")()] == [cid]
        tool_fn(mod, "log_interaction")(cid, "call", "Discussed SIP top-up for ELSS funds before March.")
        assert tool_fn(mod, "get_customer")(cid)["name"] == "Priya Sharma"

    def test_cross_tenant_denied_through_mcp(self, mcp_tools):
        mod, client = mcp_tools
        other = client.post("/auth/signup", json={"email": f"{uuid.uuid4()}@example.com",
                                                  "password": "correct-horse-9"}).json()["access_token"]
        foreign = client.post("/customers", headers={"Authorization": f"Bearer {other}"},
                              json={"name": "Not Yours", "email": "n@example.com"}).json()["id"]
        with pytest.raises(RuntimeError, match="404"):
            tool_fn(mod, "get_customer")(foreign)
        with pytest.raises(RuntimeError, match="404"):
            tool_fn(mod, "log_interaction")(foreign, "note", "sneaky")

    def test_bounds_enforced_through_mcp(self, mcp_tools):
        mod, _ = mcp_tools
        with pytest.raises(RuntimeError, match="422"):
            tool_fn(mod, "add_customer")("X", "x@example.com",
                                         attributes={f"k{i}": "v" for i in range(51)})

    def test_gate_refusal_surfaces_to_agent(self, mcp_tools, monkeypatch):
        mod, _ = mcp_tools
        from fin_crm import agent

        cid = tool_fn(mod, "add_customer")("Priya Sharma", "priya@example.com")["id"]
        tool_fn(mod, "log_interaction")(cid, "call", "Discussed SIP top-up for ELSS funds.")
        monkeypatch.setattr(agent, "call_llm",
                            lambda ctx, instr: "Your loan of 500000 rupees was approved.")
        out = tool_fn(mod, "draft_outreach")(cid, "follow up")
        assert out["served"] is False and out["draft"] == ""
        assert "reason" in out