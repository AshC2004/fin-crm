"""JWT auth + bcrypt hashing. Identity comes from the token only."""
import uuid
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request

from .config import get_settings

_ALGO = "HS256"


def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(get_settings().bcrypt_rounds)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


def create_token(user_id: uuid.UUID) -> str:
    """Token proves identity only; role is resolved from the DB per request,
    so demotion/deletion takes effect immediately, not at token expiry."""
    s = get_settings()
    now = datetime.now(UTC)
    return jwt.encode(
        {"sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=s.jwt_ttl_minutes)},
        s.jwt_secret,
        algorithm=_ALGO,
    )


class Identity:
    def __init__(self, user_id: uuid.UUID, role: str):
        self.user_id = user_id
        self.role = role


def current_identity(request: Request) -> Identity:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    try:
        claims = jwt.decode(header[7:], get_settings().jwt_secret, algorithms=[_ALGO])
        user_id = uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(401, "invalid token")
    # DB is the authority for existence + role. Owner engine: the app role's
    # users RLS needs the identity we are still resolving (chicken-and-egg).
    from sqlalchemy.orm import Session

    from .db import get_engine
    from .models import User

    with Session(get_engine()) as session:
        user = session.get(User, user_id)
    if user is None or user.role not in ("agent", "admin"):
        raise HTTPException(401, "invalid token")
    return Identity(user_id, user.role)


RequireIdentity = Depends(current_identity)