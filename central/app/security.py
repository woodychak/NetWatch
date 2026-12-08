import hashlib
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .db import get_db
from .models import User

ALGO = "HS256"
bearer = HTTPBearer(auto_error=False)


def _jwt_key() -> str:
    return hashlib.sha256(("jwt:" + get_settings().secret).encode()).hexdigest()


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=10)).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def create_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "role": user.role,
        "tid": user.tenant_id,
        "iat": now,
        "exp": now + timedelta(minutes=get_settings().jwt_ttl_minutes),
    }
    return jwt.encode(payload, _jwt_key(), algorithm=ALGO)


def decode_token(token: str) -> dict:
    return jwt.decode(token, _jwt_key(), algorithms=[ALGO])


async def user_from_token(db: AsyncSession, token: str) -> User | None:
    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        return None
    user = await db.get(User, int(payload["sub"]))
    if not user or not user.active:
        return None
    return user


async def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    if not creds:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    user = await user_from_token(db, creds.credentials)
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")
    return user


async def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin role required")
    return user


def tenant_scope(user: User) -> int | None:
    """None = all tenants (admin); otherwise the only tenant the user may see."""
    if user.role == "admin":
        return None
    if user.tenant_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User has no tenant")
    return user.tenant_id


def ensure_tenant(user: User, tenant_id: int) -> None:
    scope = tenant_scope(user)
    if scope is not None and scope != tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
