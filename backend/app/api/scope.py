"""Who may see which client.

SUPERADMIN, DEALER and RISK_MANAGER see every client. An ADMIN is a sub-broker: only the clients whose
`owner_admin_id` is that admin (clients whose ID the admin created, or who registered with the admin's
referral code). For anyone else's client the answer is "not found", so its existence is not revealed.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.models import TradingAccount, User
from app.models.enums import UserRole


def scoped(actor: User) -> bool:
    return actor.role == UserRole.ADMIN


def own_clients(actor: User):
    """A condition to add to a query that has `users` in it, or None when the actor sees everyone."""
    return User.owner_admin_id == actor.id if scoped(actor) else None


async def check_user(s: AsyncSession, actor: User, user_id: uuid.UUID) -> None:
    if not scoped(actor):
        return
    owner = await s.scalar(select(User.owner_admin_id).where(User.id == user_id))
    if owner != actor.id:
        raise ApiError(404, "USER_NOT_FOUND", "no such user")


async def check_login(s: AsyncSession, actor: User, login: int) -> None:
    if not scoped(actor):
        return
    owner = await s.scalar(select(User.owner_admin_id).join(TradingAccount, TradingAccount.user_id == User.id)
                           .where(TradingAccount.login == login))
    if owner != actor.id:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
