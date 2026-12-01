"""Support chat: one conversation per user.

While `with_staff` is set the help bot stays silent and the team answers; `waiting` says the team
owes a reply."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Identity, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, enum_col
from app.models.enums import SupportSender


class SupportThread(Base):
    __tablename__ = "support_threads"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    with_staff: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    waiting: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    read_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    # the client cleared the chat up to here: hidden from them, still kept for the team
    cleared_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SupportMessage(Base):
    __tablename__ = "support_messages"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("support_threads.user_id", ondelete="CASCADE"), nullable=False
    )
    sender: Mapped[SupportSender] = mapped_column(enum_col(SupportSender), nullable=False)
    author_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    body: Mapped[str] = mapped_column(String(2000), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_support_messages_user_id", "user_id", "id"),)
