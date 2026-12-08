"""Agent layer: LLM-drafted customer outreach, groundedness-gated and audited.

Every call: fetch context under the caller's RLS session -> prompt an
OpenAI-compatible endpoint -> score the draft against the exact context sent
-> serve only above threshold -> write an audit_log row either way.
No key configured => 503, never a silent fake draft.
"""
import uuid

import httpx
from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from .auth import Identity, RequireIdentity
from .config import get_settings
from .db import rls_session
from .groundedness import groundedness
from .models import AuditLog, Customer, Interaction
from .schemas import DraftOut, DraftRequest

router = APIRouter(prefix="/agent", tags=["agent"])

_SYSTEM = (
    "You draft short customer outreach for a financial-services CRM. "
    "Use ONLY facts present in the provided customer context. Never invent "
    "products, numbers, dates, or commitments. If context is insufficient, "
    "write a brief generic check-in without specifics."
)


def build_context(customer: Customer, interactions: list[Interaction]) -> str:
    lines = [
        f"Customer: {customer.name}",
        f"Email: {customer.email}",
        f"Status: {customer.status}",
        f"Attributes: {customer.attributes}",
        "Recent interactions:",
    ]
    lines += [f"- [{i.kind}] {i.body}" for i in interactions[:20]]
    return "\n".join(lines)


def call_llm(context: str, instruction: str) -> str:
    s = get_settings()
    if not s.llm_api_key:
        raise HTTPException(503, "agent LLM not configured (set CRM_LLM_API_KEY)")
    resp = httpx.post(
        f"{s.llm_base_url}/chat/completions",
        headers={"Authorization": f"Bearer {s.llm_api_key}"},
        json={
            "model": s.llm_model,
            "messages": [
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": f"CONTEXT:\n{context}\n\nINSTRUCTION:\n{instruction}"},
            ],
            "temperature": 0.3,
        },
        timeout=s.llm_timeout_seconds,
    )
    if resp.status_code != 200:
        raise HTTPException(502, "upstream LLM error")
    try:
        return resp.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise HTTPException(502, "malformed LLM response")


@router.post("/customers/{customer_id}/draft", response_model=DraftOut)
def draft_outreach(customer_id: uuid.UUID, req: DraftRequest, identity: Identity = RequireIdentity) -> DraftOut:
    with rls_session(identity.user_id, identity.role) as session:
        customer = session.get(Customer, customer_id)
        if customer is None:  # RLS already hides other agents' customers
            raise HTTPException(404, "customer not found")
        interactions = list(
            session.scalars(
                select(Interaction)
                .where(Interaction.customer_id == customer_id)
                .order_by(Interaction.created_at.desc())
                .limit(20)
            )
        )
        context = build_context(customer, interactions)
        draft = call_llm(context, req.instruction)
        score = groundedness(draft, context)
        served = score >= get_settings().groundedness_threshold
        session.add(
            AuditLog(
                user_id=identity.user_id,
                action="agent.draft" if served else "agent.draft.rejected",
                customer_id=customer_id,
                detail={
                    "instruction": req.instruction,
                    "groundedness": round(score, 4),
                    "model": get_settings().llm_model,
                    "served": served,
                    # Refusal is not deletion: the draft is retained in the
                    # owner/admin-scoped audit row so review can rescue heavy
                    # paraphrases and catch vocabulary-reusing fabrications.
                    **({} if served else {"draft": draft}),
                },
            )
        )
    if not served:
        return DraftOut(draft="", groundedness=round(score, 4), served=False,
                        reason="draft below groundedness threshold; not served")
    return DraftOut(draft=draft, groundedness=round(score, 4), served=True)