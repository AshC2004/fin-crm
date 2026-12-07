"""CRM core API: auth + customers + interactions, all RLS-scoped."""
import uuid

from fastapi import APIRouter, FastAPI, HTTPException, status
from sqlalchemy import select

from .agent import router as agent_router
from .auth import Identity, RequireIdentity, create_token, hash_password, verify_password
from .db import get_engine, rls_session
from .models import Base, Customer, Interaction, User
from .schemas import (
    CustomerCreate,
    CustomerOut,
    CustomerUpdate,
    InteractionCreate,
    InteractionOut,
    LoginRequest,
    SignupRequest,
    TokenResponse,
)

router = APIRouter()


@router.post("/auth/signup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def signup(req: SignupRequest) -> TokenResponse:
    # Bootstrap path runs as the table owner; users RLS allows self-read after.
    from sqlalchemy.orm import Session

    with Session(get_engine()) as session, session.begin():
        exists = session.scalar(select(User.id).where(User.email == req.email))
        if exists:
            raise HTTPException(409, "email already registered")
        user = User(email=req.email, password_hash=hash_password(req.password), role="agent")
        session.add(user)
        session.flush()
        return TokenResponse(access_token=create_token(user.id, user.role))


@router.post("/auth/login", response_model=TokenResponse)
def login(req: LoginRequest) -> TokenResponse:
    from sqlalchemy.orm import Session

    with Session(get_engine()) as session:
        user = session.scalar(select(User).where(User.email == req.email))
    if user is None or not verify_password(req.password, user.password_hash):
        raise HTTPException(401, "invalid credentials")
    return TokenResponse(access_token=create_token(user.id, user.role))


@router.get("/customers", response_model=list[CustomerOut])
def list_customers(identity: Identity = RequireIdentity) -> list[CustomerOut]:
    with rls_session(identity.user_id, identity.role) as session:
        rows = session.scalars(select(Customer).order_by(Customer.created_at.desc()).limit(200))
        return [CustomerOut.model_validate(c, from_attributes=True) for c in rows]


@router.post("/customers", response_model=CustomerOut, status_code=status.HTTP_201_CREATED)
def create_customer(req: CustomerCreate, identity: Identity = RequireIdentity) -> CustomerOut:
    with rls_session(identity.user_id, identity.role) as session:
        customer = Customer(owner_id=identity.user_id, **req.model_dump())
        session.add(customer)
        session.flush()
        return CustomerOut.model_validate(customer, from_attributes=True)


def _visible_customer(session, customer_id: uuid.UUID) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:  # RLS hides others' rows: indistinguishable from missing
        raise HTTPException(404, "customer not found")
    return customer


@router.get("/customers/{customer_id}", response_model=CustomerOut)
def get_customer(customer_id: uuid.UUID, identity: Identity = RequireIdentity) -> CustomerOut:
    with rls_session(identity.user_id, identity.role) as session:
        return CustomerOut.model_validate(_visible_customer(session, customer_id), from_attributes=True)


@router.patch("/customers/{customer_id}", response_model=CustomerOut)
def update_customer(customer_id: uuid.UUID, req: CustomerUpdate, identity: Identity = RequireIdentity) -> CustomerOut:
    with rls_session(identity.user_id, identity.role) as session:
        customer = _visible_customer(session, customer_id)
        for field, value in req.model_dump(exclude_unset=True, exclude_none=True).items():
            setattr(customer, field, value)
        session.flush()
        return CustomerOut.model_validate(customer, from_attributes=True)


@router.get("/customers/{customer_id}/interactions", response_model=list[InteractionOut])
def list_interactions(customer_id: uuid.UUID, identity: Identity = RequireIdentity) -> list[InteractionOut]:
    with rls_session(identity.user_id, identity.role) as session:
        _visible_customer(session, customer_id)
        rows = session.scalars(
            select(Interaction)
            .where(Interaction.customer_id == customer_id)
            .order_by(Interaction.created_at.desc())
            .limit(100)
        )
        return [InteractionOut.model_validate(i, from_attributes=True) for i in rows]


@router.post(
    "/customers/{customer_id}/interactions",
    response_model=InteractionOut,
    status_code=status.HTTP_201_CREATED,
)
def create_interaction(
    customer_id: uuid.UUID, req: InteractionCreate, identity: Identity = RequireIdentity
) -> InteractionOut:
    with rls_session(identity.user_id, identity.role) as session:
        _visible_customer(session, customer_id)
        interaction = Interaction(customer_id=customer_id, author_id=identity.user_id, **req.model_dump())
        session.add(interaction)
        session.flush()
        return InteractionOut.model_validate(interaction, from_attributes=True)


def create_app() -> FastAPI:
    app = FastAPI(title="fin-crm", version="0.1.0")
    app.include_router(router)
    app.include_router(agent_router)
    return app


app = create_app()

__all__ = ["Base", "app", "create_app"]