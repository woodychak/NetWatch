from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AuditLog, User


async def record(
    db: AsyncSession,
    action: str,
    *,
    user: User | None = None,
    user_email: str | None = None,
    target_type: str = "",
    target_id: object = "",
    detail: dict | None = None,
    request: Request | None = None,
    commit: bool = True,
) -> None:
    ip = ""
    if request is not None:
        ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    db.add(
        AuditLog(
            user_id=user.id if user else None,
            user_email=user.email if user else (user_email or ""),
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id != "" else "",
            detail=detail or {},
            ip=ip,
        )
    )
    if commit:
        await db.commit()
