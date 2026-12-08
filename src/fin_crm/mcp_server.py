"""MCP surface for fin-crm — agents operate the CRM through the real API.

Every tool call goes over HTTP with the configured agent's JWT, so RLS,
schema bounds, and the groundedness gate apply exactly as they do for a
human client. There is no direct DB path here: an agent literally cannot
bypass the controls a human cannot bypass.

Run: fin-crm-mcp   (env: FIN_CRM_URL, FIN_CRM_EMAIL, FIN_CRM_PASSWORD)
"""
import os
from typing import Literal

import httpx
from fastmcp import FastMCP

mcp = FastMCP(
    "fin-crm",
    instructions=(
        "CRM tools scoped to the signed-in agent's own customers. "
        "Drafts are groundedness-gated: served=false means the draft was "
        "refused for inventing facts; do not retry with the same instruction."
    ),
)

_BASE = os.environ.get("FIN_CRM_URL", "http://localhost:8000")
_EMAIL = os.environ.get("FIN_CRM_EMAIL", "")
_PASSWORD = os.environ.get("FIN_CRM_PASSWORD", "")
_token: str | None = None


def _headers() -> dict:
    global _token
    if _token is None:
        if not _EMAIL or not _PASSWORD:
            raise RuntimeError("FIN_CRM_EMAIL and FIN_CRM_PASSWORD must be set")
        resp = httpx.post(
            f"{_BASE}/auth/login", json={"email": _EMAIL, "password": _PASSWORD}, timeout=15
        )
        if resp.status_code != 200:
            raise RuntimeError("fin-crm login failed")
        _token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {_token}"}


def _request(method: str, path: str, **kwargs) -> dict | list:
    global _token
    resp = httpx.request(method, f"{_BASE}{path}", headers=_headers(), timeout=30, **kwargs)
    if resp.status_code == 401:  # expired token: re-login once, never loop
        _token = None
        resp = httpx.request(method, f"{_BASE}{path}", headers=_headers(), timeout=30, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"fin-crm error {resp.status_code}: {resp.json().get('detail', 'request failed')}")
    return resp.json()


@mcp.tool
def list_customers() -> list[dict]:
    """List the agent's own customers (id, name, status). Admins see all."""
    return [{"id": c["id"], "name": c["name"], "status": c["status"]} for c in _request("GET", "/customers")]


@mcp.tool
def get_customer(customer_id: str) -> dict:
    """Fetch one customer by UUID. 404 for customers owned by other agents."""
    return _request("GET", f"/customers/{customer_id}")


@mcp.tool
def add_customer(name: str, email: str, phone: str = "", attributes: dict | None = None) -> dict:
    """Create a customer owned by the signed-in agent. Attributes: flat scalar map."""
    body = {"name": name, "email": email, "phone": phone, "attributes": attributes or {}}
    return _request("POST", "/customers", json=body)


@mcp.tool
def log_interaction(customer_id: str, kind: Literal["note", "call", "email", "meeting"], body: str) -> dict:
    """Append a note/call/email/meeting to a customer's timeline."""
    return _request("POST", f"/customers/{customer_id}/interactions", json={"kind": kind, "body": body})


@mcp.tool
def draft_outreach(customer_id: str, instruction: str) -> dict:
    """Draft outreach grounded in the customer record. served=false ⇒ refused
    by the groundedness gate (hallucination); the decision is audited either way."""
    return _request("POST", f"/agent/customers/{customer_id}/draft", json={"instruction": instruction})


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()