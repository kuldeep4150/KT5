"""Framing (4-byte big-endian length + JSON) and message parsing."""

from __future__ import annotations

import asyncio
import re
import struct
from decimal import Decimal
from typing import Annotated, Any, Literal

import orjson
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

PROTOCOL_VERSION = 1
_HEADER = struct.Struct(">I")


class ProtocolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ------------------------------------------------------------------ framing
async def read_frame(reader: asyncio.StreamReader, max_bytes: int) -> dict[str, Any]:
    """Read one frame. Raises IncompleteReadError on EOF, ProtocolError on bad data."""
    (length,) = _HEADER.unpack(await reader.readexactly(_HEADER.size))
    if length == 0 or length > max_bytes:
        raise ProtocolError("FRAME_SIZE", f"frame length {length} outside 1..{max_bytes}")
    payload = await reader.readexactly(length)
    try:
        obj = orjson.loads(payload)
    except orjson.JSONDecodeError as exc:
        raise ProtocolError("BAD_MESSAGE", f"invalid JSON: {exc}") from None
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
        raise ProtocolError("BAD_MESSAGE", "frame must be a JSON object with a string 'type'")
    return obj


def encode_frame(obj: dict[str, Any]) -> bytes:
    payload = orjson.dumps(obj)  # compact; the EA matches '"type":"welcome"' literally
    return _HEADER.pack(len(payload)) + payload


# ------------------------------------------------------------------ decimals
# Must fit the PRICE column, NUMERIC(18, 8): at most 10 integer and 8 fractional
# digits. A wider value would pass validation, then fail the batched tick INSERT
# and take the whole batch (up to 1000 good ticks) down with it.
_DECIMAL_RE = re.compile(r"^\d{1,10}(\.\d{1,8})?$")


def _decimal_str(v: object) -> Decimal:
    # Prices must arrive as strings: a JSON number would already be a binary float.
    if not isinstance(v, str) or not _DECIMAL_RE.fullmatch(v):
        raise ValueError("must be a non-negative decimal string, e.g. \"1.08123\"")
    return Decimal(v)


def _optional_decimal_str(v: object) -> Decimal | None:
    if v is None or v == "":
        return None
    d = _decimal_str(v)
    return None if d == 0 else d


DecimalStr = Annotated[Decimal, BeforeValidator(_decimal_str)]
OptionalDecimalStr = Annotated[Decimal | None, BeforeValidator(_optional_decimal_str)]


# ------------------------------------------------------------------ messages
class _Msg(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Hello(_Msg):
    type: Literal["hello"]
    v: int
    source: str = Field(min_length=1, max_length=64)
    key: str = Field(min_length=16, max_length=256, repr=False)
    session: int
    tz_offset_s: int = 0
    terminal: dict[str, Any] = Field(default_factory=dict)
    symbols: list[str] = Field(default_factory=list, max_length=500)


class Heartbeat(_Msg):
    type: Literal["hb"]
    seq: int
    t: int
    connected: bool = True
    tz: int | None = None


class SymbolSpec(_Msg):
    s: str = Field(min_length=1, max_length=64)
    digits: int = Field(ge=0, le=8)
    point: DecimalStr
    contract: DecimalStr
    tick_size: DecimalStr
    vmin: DecimalStr
    vmax: DecimalStr
    vstep: DecimalStr
    base: str = ""
    profit: str = ""
    margin: str = ""


class Spec(_Msg):
    type: Literal["spec"]
    seq: int
    spec: SymbolSpec


class TickItem(_Msg):
    seq: int
    symbol: str = Field(min_length=1, max_length=64)
    bid: DecimalStr
    ask: DecimalStr
    high: OptionalDecimalStr = None
    low: OptionalDecimalStr = None
    ts: int
    refresh: bool = False

    @model_validator(mode="before")
    @classmethod
    def _from_array(cls, v: Any) -> Any:
        if isinstance(v, list):
            if len(v) != 8:
                raise ValueError("tick item must have 8 elements")
            seq, symbol, bid, ask, high, low, ts, refresh = v
            if refresh not in (0, 1):
                raise ValueError("refresh flag must be 0 or 1")
            return dict(seq=seq, symbol=symbol, bid=bid, ask=ask, high=high, low=low, ts=ts,
                        refresh=bool(refresh))
        return v


class Ticks(_Msg):
    type: Literal["ticks"]
    q: list[TickItem] = Field(min_length=1, max_length=1000)


Message = Hello | Heartbeat | Spec | Ticks
_TYPES: dict[str, type[_Msg]] = {"hello": Hello, "hb": Heartbeat, "spec": Spec, "ticks": Ticks}


def parse_message(obj: dict[str, Any]) -> Message:
    model = _TYPES.get(obj.get("type", ""))
    if model is None:
        raise ProtocolError("BAD_MESSAGE", f"unknown message type {obj.get('type')!r}")
    try:
        return model.model_validate(obj)  # type: ignore[return-value]
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(p) for p in first["loc"])
        raise ProtocolError("BAD_MESSAGE", f"{obj['type']}: {loc}: {first['msg']}") from None


def error_frame(code: str, message: str) -> bytes:
    return encode_frame({"type": "error", "code": code, "msg": message})
