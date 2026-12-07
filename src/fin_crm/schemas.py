"""Request/response schemas — typed boundary, unknown fields rejected."""
import uuid
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignupRequest(Strict):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(Strict):
    email: EmailStr
    password: str = Field(max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


def _bound_attributes(v: dict) -> dict:
    if len(v) > 50:
        raise ValueError("attributes: at most 50 keys")
    for k, val in v.items():
        if len(k) > 100:
            raise ValueError("attributes: key too long")
        if isinstance(val, str) and len(val) > 1000:
            raise ValueError("attributes: value too long")
    return v


# Flat string->scalar map, bounded identically on create AND update paths.
BoundedAttributes = Annotated[dict[str, str | int | float | bool], AfterValidator(_bound_attributes)]


class CustomerCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    phone: str = Field(default="", max_length=32)
    status: Literal["lead", "active", "dormant", "churned"] = "lead"
    attributes: BoundedAttributes = Field(default_factory=dict)


class CustomerUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    phone: str | None = Field(default=None, max_length=32)
    status: Literal["lead", "active", "dormant", "churned"] | None = None
    attributes: BoundedAttributes | None = None


class CustomerOut(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    email: str
    phone: str
    status: str
    attributes: dict


class InteractionCreate(Strict):
    kind: Literal["note", "call", "email", "meeting"]
    body: str = Field(min_length=1, max_length=10_000)


class InteractionOut(BaseModel):
    id: uuid.UUID
    customer_id: uuid.UUID
    author_id: uuid.UUID
    kind: str
    body: str


class DraftRequest(Strict):
    instruction: str = Field(min_length=1, max_length=2_000)


class DraftOut(BaseModel):
    draft: str
    groundedness: float
    served: bool
    reason: str = ""