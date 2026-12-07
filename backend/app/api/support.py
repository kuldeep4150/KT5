"""Support chat: the client talks to the help bot or the team; staff answer in the back office."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    STAFF_READ,
    STAFF_WRITE,
    client_ip,
    current_user,
    limiter_of,
    require_roles,
    sessionmaker_of,
    transaction,
)
from app.api.scope import check_user, own_clients
from app.core.errors import ApiError
from app.models import SupportMessage, SupportThread, User
from app.models.enums import ActorType, SupportSender
from app.services import support_bot
from app.services.audit import audit

router = APIRouter(prefix="/api/v1", tags=["support"])
SHOWN = 200
PER_5_MIN = 20
PER_DAY = 200
CLOSED = "Our team has closed this conversation. Ask me anything else, or press Talk to our team."


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    body: str = Field(min_length=1, max_length=1000)


class ReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    body: str = Field(min_length=1, max_length=2000)


async def _thread(s: AsyncSession, user_id: uuid.UUID) -> SupportThread:
    """The user's conversation, created on first use and locked: its messages stay in order."""
    await s.execute(insert(SupportThread).values(user_id=user_id).on_conflict_do_nothing(index_elements=["user_id"]))
    return await s.scalar(select(SupportThread).where(SupportThread.user_id == user_id).with_for_update())


async def _say(s: AsyncSession, thread: SupportThread, sender: SupportSender, body: str,
               author: uuid.UUID | None = None) -> None:
    s.add(SupportMessage(user_id=thread.user_id, sender=sender, body=body, author_id=author))
    thread.updated_at = datetime.now(UTC)
    await s.flush()


async def _messages(s: AsyncSession, user_id: uuid.UUID, after: int = 0) -> list[dict]:
    rows = (await s.scalars(select(SupportMessage).where(SupportMessage.user_id == user_id, SupportMessage.id > after)
                            .order_by(SupportMessage.id.desc()).limit(SHOWN))).all()
    return [{"id": m.id, "sender": m.sender.value, "body": m.body, "at": m.created_at.isoformat()}
            for m in reversed(rows)]


async def _view(s: AsyncSession, user_id: uuid.UUID) -> dict:
    t = await s.get(SupportThread, user_id)
    unread = 0
    if t is not None:
        unread = await s.scalar(select(func.count()).select_from(SupportMessage).where(
            SupportMessage.user_id == user_id, SupportMessage.sender == SupportSender.STAFF,
            SupportMessage.id > t.read_id))
    return {"with_staff": bool(t and t.with_staff), "waiting": bool(t and t.waiting), "unread": unread,
            "messages": await _messages(s, user_id, t.cleared_id if t else 0),
            "questions": list(support_bot.QUESTIONS)}


async def _limit(request: Request, user: User) -> None:
    lim = limiter_of(request)
    if lim is None:
        return
    for name, limit, window in (("support", PER_5_MIN, 300), ("support-day", PER_DAY, 86400)):
        if (wait := await lim.consume(name, str(user.id), limit, window)) is not None:
            raise ApiError(429, "TOO_MANY_REQUESTS", "too many messages; please wait a little",
                           headers={"Retry-After": str(wait)})


@router.get("/support")
async def conversation(request: Request, user: User = Depends(current_user)) -> dict:
    async with sessionmaker_of(request)() as s:
        return await _view(s, user.id)


@router.post("/support/messages", status_code=status.HTTP_201_CREATED)
async def send(body: MessageIn, request: Request, user: User = Depends(current_user)) -> dict:
    await _limit(request, user)
    async with transaction(request) as s:
        thread = await _thread(s, user.id)
        await _say(s, thread, SupportSender.CLIENT, body.body)
        if thread.with_staff:  # a person is handling this: the bot stays out of it
            thread.waiting = True
        else:
            reply = support_bot.answer(body.body)
            thread.with_staff = thread.waiting = reply.to_staff
            await _say(s, thread, SupportSender.BOT, reply.text)
        return await _view(s, user.id)


@router.post("/support/human")
async def ask_for_a_person(request: Request, user: User = Depends(current_user)) -> dict:
    await _limit(request, user)
    async with transaction(request) as s:
        thread = await _thread(s, user.id)
        if not thread.with_staff:
            thread.with_staff = thread.waiting = True
            await _say(s, thread, SupportSender.BOT, support_bot.HANDOVER)
        return await _view(s, user.id)


@router.post("/support/clear")
async def clear(request: Request, user: User = Depends(current_user)) -> dict:
    """Empty the client's chat window. The team keeps the record; a request still waiting for a
    reply stays open, so the answer arrives."""
    await _limit(request, user)
    async with transaction(request) as s:
        thread = await s.get(SupportThread, user.id, with_for_update=True)
        if thread is not None:
            last = await s.scalar(select(func.max(SupportMessage.id)).where(SupportMessage.user_id == user.id))
            thread.cleared_id = thread.read_id = last or 0
            if not thread.waiting:
                thread.with_staff = False
            await s.flush()
        return await _view(s, user.id)


class ReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(ge=0, le=2**62)


@router.post("/support/read", status_code=status.HTTP_204_NO_CONTENT)
async def read(body: ReadIn, request: Request, user: User = Depends(current_user)) -> None:
    async with transaction(request) as s:
        thread = await s.get(SupportThread, user.id, with_for_update=True)
        if thread is not None:
            thread.read_id = max(thread.read_id, body.id)


# ------------------------------------------------------------------ back office
@router.get("/admin/support")
async def threads(request: Request, waiting: bool = Query(default=False), limit: int = Query(default=100, ge=1, le=500),
                  actor: User = Depends(require_roles(*STAFF_READ))) -> dict:
    """Conversations that involve the team: those waiting for a reply first, then the latest."""
    last = (select(SupportMessage.user_id, func.max(SupportMessage.id).label("id"))
            .group_by(SupportMessage.user_id).subquery())
    stmt = (select(SupportThread, User.email, User.full_name, User.phone, SupportMessage.body)
            .join(User, User.id == SupportThread.user_id)
            .join(last, last.c.user_id == SupportThread.user_id)
            .join(SupportMessage, SupportMessage.id == last.c.id))
    mine = own_clients(actor)
    if mine is not None:
        stmt = stmt.where(mine)
    if waiting:
        stmt = stmt.where(SupportThread.waiting)
    count_q = select(func.count()).select_from(SupportThread).where(SupportThread.waiting)
    if mine is not None:
        count_q = count_q.join(User, User.id == SupportThread.user_id).where(mine)
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(stmt.order_by(SupportThread.waiting.desc(), SupportThread.updated_at.desc())
                                .limit(limit))).all()
        count = await s.scalar(count_q)
    return {"waiting": count, "threads": [
        {"user_id": str(t.user_id), "email": email, "name": name, "phone": phone, "waiting": t.waiting,
         "with_staff": t.with_staff, "at": t.updated_at.isoformat(), "last": text[:120]}
        for t, email, name, phone, text in rows]}


@router.get("/admin/support/{user_id}")
async def one_thread(user_id: uuid.UUID, request: Request, actor: User = Depends(require_roles(*STAFF_READ))) -> dict:
    async with sessionmaker_of(request)() as s:
        await check_user(s, actor, user_id)
        t = await s.get(SupportThread, user_id)
        if t is None:
            raise ApiError(404, "CONVERSATION_NOT_FOUND", "no such conversation")
        return {"with_staff": t.with_staff, "waiting": t.waiting, "messages": await _messages(s, user_id)}


async def _existing(s: AsyncSession, user_id: uuid.UUID) -> SupportThread:
    t = await s.get(SupportThread, user_id, with_for_update=True)
    if t is None:
        raise ApiError(404, "CONVERSATION_NOT_FOUND", "no such conversation")
    return t


@router.post("/admin/support/{user_id}/reply", status_code=status.HTTP_204_NO_CONTENT)
async def reply(user_id: uuid.UUID, body: ReplyIn, request: Request,
                actor: User = Depends(require_roles(*STAFF_WRITE))) -> None:
    async with transaction(request) as s:
        await check_user(s, actor, user_id)
        thread = await _existing(s, user_id)
        await _say(s, thread, SupportSender.STAFF, body.body, author=actor.id)
        thread.with_staff, thread.waiting = True, False
        audit(s, actor_type=ActorType.USER, actor_user_id=actor.id, action="support.reply", entity_type="user",
              entity_id=str(user_id), after={"length": len(body.body)}, ip=client_ip(request))


@router.post("/admin/support/{user_id}/close", status_code=status.HTTP_204_NO_CONTENT)
async def close(user_id: uuid.UUID, request: Request, actor: User = Depends(require_roles(*STAFF_WRITE))) -> None:
    """Hand the conversation back to the help bot."""
    async with transaction(request) as s:
        await check_user(s, actor, user_id)
        thread = await _existing(s, user_id)
        if not thread.with_staff:
            return
        thread.with_staff = thread.waiting = False
        await _say(s, thread, SupportSender.BOT, CLOSED)
        audit(s, actor_type=ActorType.USER, actor_user_id=actor.id, action="support.close", entity_type="user",
              entity_id=str(user_id), ip=client_ip(request))
