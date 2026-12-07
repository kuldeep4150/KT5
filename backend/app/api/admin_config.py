"""Back-office: symbol settings, group conditions, per-group overrides, exposure limits.

Staff read; ADMIN / SUPERADMIN write; every change is audited with before/after.
Prices (spread) apply within KT5_PRICING_REFRESH_S; feed settings (stale/spike,
source symbol) within KT5_INSTRUMENT_REFRESH_S. Digits and contract size can't
be edited: open positions were booked against them.
"""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.api.admin_ops import open_position_count
from app.api.deps import GLOBAL_WRITE, STAFF_READ, client_ip, require_roles, sessionmaker_of, transaction
from app.core.errors import ApiError
from app.models import AccountGroup, ExposureLimit, GroupSymbol, Instrument, Order, User
from app.models.enums import ActorType, OrderState, SwapMode, SymbolTradeMode
from app.services.audit import audit

router = APIRouter(prefix="/api/v1/admin", tags=["admin-config"])

MAX_MARKUP = 5000  # points; a fat-finger spread would fire stop-losses and stop-outs book-wide


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _dec(**kw):
    return Field(default=None, max_digits=14, decimal_places=4, **kw)


class InstrumentPatch(_In):
    description: str | None = Field(default=None, max_length=128)
    source_symbol: str | None = Field(default=None, min_length=1, max_length=64)
    spread_markup_points: int | None = Field(default=None, ge=0, le=MAX_MARKUP)
    min_spread_points: int | None = Field(default=None, ge=0, le=MAX_MARKUP)
    stops_level_points: int | None = Field(default=None, ge=0, le=100_000)
    freeze_level_points: int | None = Field(default=None, ge=0, le=100_000)
    max_deviation_points: int | None = Field(default=None, ge=0, le=100_000)
    volume_min: Decimal | None = _dec(gt=0)
    volume_max: Decimal | None = _dec(gt=0)
    volume_step: Decimal | None = _dec(gt=0)
    margin_rate: Decimal | None = Field(default=None, gt=0, le=100, max_digits=7, decimal_places=4)
    swap_mode: SwapMode | None = None
    swap_long: Decimal | None = Field(default=None, max_digits=10, decimal_places=2)
    swap_short: Decimal | None = Field(default=None, max_digits=10, decimal_places=2)
    triple_swap_day: int | None = Field(default=None, ge=0, le=7)
    trade_mode: SymbolTradeMode | None = None
    stale_after_ms: int | None = Field(default=None, ge=500, le=600_000)
    max_tick_jump_pct: Decimal | None = Field(default=None, gt=0, le=100, max_digits=7, decimal_places=4)
    spike_confirm_ticks: int | None = Field(default=None, ge=1, le=20)
    sort_order: int | None = Field(default=None, ge=0, le=100_000)
    is_active: bool | None = None


class GroupPatch(_In):
    default_leverage: int | None = Field(default=None, ge=1, le=2000)
    max_leverage: int | None = Field(default=None, ge=1, le=2000)
    margin_call_level: Decimal | None = Field(default=None, gt=0, le=1000, max_digits=8, decimal_places=2)
    stop_out_level: Decimal | None = Field(default=None, ge=0, le=1000, max_digits=8, decimal_places=2)
    commission_per_lot: Decimal | None = Field(default=None, ge=0, le=10_000, max_digits=9, decimal_places=2)
    negative_balance_protection: bool | None = None
    forfeit_credit_on_stop_out: bool | None = None
    min_close_seconds: int | None = Field(default=None, ge=0, le=86_400)


class OverrideIn(_In):
    """null = inherit the instrument / group value."""
    enabled: bool = True
    spread_markup_points: int | None = Field(default=None, ge=0, le=MAX_MARKUP)
    commission_per_lot: Decimal | None = Field(default=None, ge=0, le=10_000, max_digits=9, decimal_places=2)
    swap_long: Decimal | None = Field(default=None, max_digits=10, decimal_places=2)
    swap_short: Decimal | None = Field(default=None, max_digits=10, decimal_places=2)


class LimitIn(_In):
    group_id: int | None = None
    instrument_id: int | None = None
    max_position_lots: Decimal | None = _dec(gt=0)
    max_account_gross_lots: Decimal | None = _dec(gt=0)
    max_open_positions: int | None = Field(default=None, ge=1, le=100_000)
    max_house_net_lots: Decimal | None = _dec(gt=0)
    is_active: bool = True


def _plain(v: object) -> object:
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    return getattr(v, "value", v)


def _row(obj, fields) -> dict:
    return {f: _plain(getattr(obj, f)) for f in fields}


INSTRUMENT_FIELDS = ("id", "symbol", "asset_class", "digits", "contract_size", *InstrumentPatch.model_fields)
GROUP_FIELDS = ("id", "name", "account_type", "currency", "lot_multiplier", *GroupPatch.model_fields)
LIMIT_FIELDS = ("id", *LimitIn.model_fields)


def _changes(body: _In) -> dict:
    changes = body.model_dump(exclude_unset=True)
    nulls = [k for k, v in changes.items() if v is None]
    if nulls:
        raise ApiError(422, "INVALID_VALUE", f"{', '.join(nulls)} cannot be empty")
    if not changes:
        raise ApiError(422, "NO_CHANGES", "nothing to update")
    return changes


# ------------------------------------------------------------------ instruments
@router.get("/instruments")
async def instruments(request: Request, _: User = Depends(require_roles(*STAFF_READ))) -> list[dict]:
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(Instrument).order_by(Instrument.sort_order, Instrument.symbol))).all()
    return [_row(i, INSTRUMENT_FIELDS) for i in rows]


@router.patch("/instruments/{instrument_id}")
async def patch_instrument(instrument_id: int, body: InstrumentPatch, request: Request,
                           actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> dict:
    changes = _changes(body)
    try:
        async with transaction(request) as s:
            inst = await s.scalar(select(Instrument).where(Instrument.id == instrument_id).with_for_update())
            if inst is None:
                raise ApiError(404, "UNKNOWN_SYMBOL", "no such instrument")
            merged = {k: changes.get(k, getattr(inst, k)) for k in ("volume_min", "volume_max", "volume_step")}
            if merged["volume_max"] < merged["volume_min"] or \
                    (merged["volume_max"] - merged["volume_min"]) % merged["volume_step"] != 0:
                raise ApiError(422, "INVALID_VOLUME_RULES", "maximum must be minimum plus a whole number of steps")
            if changes.get("is_active") is False and inst.is_active:
                pending = await s.scalar(select(func.count()).select_from(Order).where(
                    Order.instrument_id == inst.id, Order.state == OrderState.PLACED)) or 0
                held = await open_position_count(s, inst.id)
                if held or pending:
                    raise ApiError(409, "SYMBOL_IN_USE",
                                   f"{held} open positions and {pending} pending orders: set trade mode to "
                                   "CLOSE_ONLY and wait until they are gone")
            before = _row(inst, changes)
            for k, v in changes.items():
                setattr(inst, k, v)
            await s.flush()
            await s.refresh(inst)
            audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="instrument.update",
                  entity_type="instrument", entity_id=inst.symbol, before=before, after=_row(inst, changes),
                  ip=client_ip(request))
            out = _row(inst, INSTRUMENT_FIELDS)
    except IntegrityError:
        raise ApiError(409, "CONFLICT", "that source symbol is already used by another instrument") from None
    return out


# ------------------------------------------------------------------ groups
@router.get("/groups")
async def groups(request: Request, _: User = Depends(require_roles(*STAFF_READ))) -> list[dict]:
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(AccountGroup).order_by(AccountGroup.id))).all()
        overrides = (await s.execute(select(GroupSymbol, Instrument.symbol)
                                     .join(Instrument, Instrument.id == GroupSymbol.instrument_id)
                                     .order_by(Instrument.symbol))).all()
    return [{**_row(g, GROUP_FIELDS),
             "overrides": [{"instrument_id": o.instrument_id, "symbol": sym, **_row(o, OverrideIn.model_fields)}
                           for o, sym in overrides if o.group_id == g.id]} for g in rows]


@router.patch("/groups/{group_id}")
async def patch_group(group_id: int, body: GroupPatch, request: Request,
                      actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> dict:
    changes = _changes(body)
    async with transaction(request) as s:
        g = await s.scalar(select(AccountGroup).where(AccountGroup.id == group_id).with_for_update())
        if g is None:
            raise ApiError(404, "GROUP_NOT_FOUND", "no such group")
        m = {k: changes.get(k, getattr(g, k)) for k in
             ("default_leverage", "max_leverage", "margin_call_level", "stop_out_level")}
        if m["default_leverage"] > m["max_leverage"]:
            raise ApiError(422, "INVALID_LEVERAGE", "default leverage can't exceed the maximum")
        if m["stop_out_level"] >= m["margin_call_level"]:
            raise ApiError(422, "INVALID_MARGIN_LEVELS", "stop-out level must be below the margin-call level")
        before = _row(g, changes)
        for k, v in changes.items():
            setattr(g, k, v)
        await s.flush()
        await s.refresh(g)
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="group.update", entity_type="group",
              entity_id=g.name, before=before, after=_row(g, changes), ip=client_ip(request))
        out = _row(g, GROUP_FIELDS)
    return out


@router.put("/groups/{group_id}/symbols/{instrument_id}")
async def put_override(group_id: int, instrument_id: int, body: OverrideIn, request: Request,
                       actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> dict:
    async with transaction(request) as s:
        g = await s.scalar(select(AccountGroup).where(AccountGroup.id == group_id).with_for_update())
        inst = await s.get(Instrument, instrument_id)
        if g is None or inst is None:
            raise ApiError(404, "NOT_FOUND", "no such group or instrument")
        row = await s.get(GroupSymbol, (group_id, instrument_id))
        before = None if row is None else _row(row, OverrideIn.model_fields)
        if row is None:
            row = GroupSymbol(group_id=group_id, instrument_id=instrument_id)
            s.add(row)
        for k, v in body.model_dump().items():
            setattr(row, k, v)
        await s.flush()
        await s.refresh(row)
        after = _row(row, OverrideIn.model_fields)
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="group_symbol.set",
              entity_type="group_symbol", entity_id=f"{g.name}:{inst.symbol}", before=before, after=after,
              ip=client_ip(request))
    return after


@router.delete("/groups/{group_id}/symbols/{instrument_id}", status_code=204)
async def delete_override(group_id: int, instrument_id: int, request: Request,
                          actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> None:
    async with transaction(request) as s:
        row = await s.get(GroupSymbol, (group_id, instrument_id))
        if row is None:
            raise ApiError(404, "NOT_FOUND", "no override for this group and symbol")
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="group_symbol.remove",
              entity_type="group_symbol", entity_id=f"{group_id}:{instrument_id}",
              before=_row(row, OverrideIn.model_fields), ip=client_ip(request))
        await s.delete(row)


# ------------------------------------------------------------------ exposure limits
@router.get("/limits")
async def limits(request: Request, _: User = Depends(require_roles(*STAFF_READ))) -> list[dict]:
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(ExposureLimit).order_by(ExposureLimit.id))).all()
    return [_row(r, LIMIT_FIELDS) for r in rows]


@router.put("/limits")
async def put_limit(body: LimitIn, request: Request, actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> dict:
    """Create or replace the limit row for a (group, instrument) scope; null scope = all."""
    values = body.model_dump()
    caps = ("max_position_lots", "max_account_gross_lots", "max_open_positions", "max_house_net_lots")
    if all(values[k] is None for k in caps):
        raise ApiError(422, "NO_LIMITS", "set at least one limit (or delete the row)")
    try:
        async with transaction(request) as s:
            row = await s.scalar(select(ExposureLimit).where(
                ExposureLimit.group_id.is_not_distinct_from(body.group_id),
                ExposureLimit.instrument_id.is_not_distinct_from(body.instrument_id)).with_for_update())
            before = None if row is None else _row(row, LIMIT_FIELDS)
            if row is None:
                row = ExposureLimit()
                s.add(row)
            for k, v in values.items():
                setattr(row, k, v)
            await s.flush()
            await s.refresh(row)
            after = _row(row, LIMIT_FIELDS)
            audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="limit.set",
                  entity_type="exposure_limit", entity_id=str(row.id), before=before, after=after,
                  ip=client_ip(request))
    except IntegrityError:
        raise ApiError(409, "CONFLICT", "unknown group or instrument, or the scope was just changed") from None
    return after


@router.delete("/limits/{limit_id}", status_code=204)
async def delete_limit(limit_id: int, request: Request, actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> None:
    async with transaction(request) as s:
        row = await s.get(ExposureLimit, limit_id)
        if row is None:
            raise ApiError(404, "NOT_FOUND", "no such limit")
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="limit.delete",
              entity_type="exposure_limit", entity_id=str(limit_id), before=_row(row, LIMIT_FIELDS),
              ip=client_ip(request))
        await s.delete(row)
