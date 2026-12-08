from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, serialize
from ..db import get_db
from ..models import Tenant, User, utcnow
from ..schemas import LoginIn
from ..security import create_token, current_user, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
async def login(body: LoginIn, request: Request, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(func.lower(User.email) == body.email.lower().strip()))).scalar_one_or_none()
    if not user or not user.active or not verify_password(body.password, user.password_hash):
        await audit.record(db, "auth.login_failed", user_email=body.email, request=request)
        raise HTTPException(401, "Invalid email or password")
    user.last_login = utcnow()
    await audit.record(db, "auth.login", user=user, request=request)
    return {"access_token": create_token(user), "token_type": "bearer", "user": await _me(db, user)}


async def _me(db: AsyncSession, user: User) -> dict:
    data = serialize.user(user)
    data["tenant_name"] = (await db.get(Tenant, user.tenant_id)).name if user.tenant_id else None
    return data


@router.get("/me")
async def me(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await _me(db, user)
