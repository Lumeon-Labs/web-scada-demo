"""Register map: decoding / encoding of Modbus holding registers.

The map is data (see config/devices.yaml), not code. Each entry says where a
value lives, how wide it is and how to scale it into engineering units.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

TYPE_WIDTH = {"uint16": 1, "int16": 1, "uint32": 2, "int32": 2}
MAX_BLOCK = 120  # Modbus allows 125 registers per read; keep a margin


@dataclass(frozen=True)
class RegisterDef:
    name: str
    address: int
    type: str = "uint16"
    scale: float = 1.0
    offset: float = 0.0
    unit: str = ""
    label: str = ""
    word_order: str = "big"  # for 32-bit values: which word comes first
    enum: dict[int, str] = field(default_factory=dict)
    deadband: float = 0.0  # alarm hysteresis in engineering units

    def __post_init__(self) -> None:
        if self.type not in TYPE_WIDTH:
            raise ValueError(f"register {self.name!r}: unknown type {self.type!r}")
        if self.word_order not in ("big", "little"):
            raise ValueError(f"register {self.name!r}: word_order must be big|little")
        if self.scale == 0:
            raise ValueError(f"register {self.name!r}: scale must not be 0")

    @property
    def count(self) -> int:
        return TYPE_WIDTH[self.type]

    @property
    def decimals(self) -> int:
        return max(0, -int(math.floor(math.log10(abs(self.scale)))))

    @property
    def title(self) -> str:
        return self.label or self.name.replace("_", " ").title()

    @classmethod
    def from_dict(cls, d: dict) -> "RegisterDef":
        d = dict(d)
        enum = {int(k): str(v) for k, v in (d.pop("enum", None) or {}).items()}
        return cls(enum=enum, **d)


def _signed(raw: int, bits: int) -> int:
    return raw - (1 << bits) if raw >= 1 << (bits - 1) else raw


def decode_one(rd: RegisterDef, words: list[int]) -> float | int:
    """Turn the raw register words of one value into a scaled number."""
    if len(words) != rd.count:
        raise ValueError(f"{rd.name}: expected {rd.count} word(s), got {len(words)}")
    if rd.count == 2:
        hi, lo = (words[0], words[1]) if rd.word_order == "big" else (words[1], words[0])
        raw = (hi << 16) | lo
        if rd.type == "int32":
            raw = _signed(raw, 32)
    else:
        raw = words[0] & 0xFFFF
        if rd.type == "int16":
            raw = _signed(raw, 16)
    value = raw * rd.scale + rd.offset
    return round(value, rd.decimals) if rd.decimals else int(round(value))


def encode_one(rd: RegisterDef, value: float) -> list[int]:
    """Inverse of decode_one; clamps to the representable range."""
    raw = int(round((value - rd.offset) / rd.scale))
    bits = 16 * rd.count
    signed = rd.type.startswith("int")
    lo, hi = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if signed else (0, (1 << bits) - 1)
    raw = max(lo, min(hi, raw)) & ((1 << bits) - 1)
    if rd.count == 2:
        words = [(raw >> 16) & 0xFFFF, raw & 0xFFFF]
        return words if rd.word_order == "big" else words[::-1]
    return [raw]


def plan_reads(defs: list[RegisterDef], max_block: int = MAX_BLOCK) -> list[tuple[int, int]]:
    """Group the map into as few (start, count) read requests as possible."""
    spans = sorted((d.address, d.address + d.count) for d in defs)
    blocks: list[list[int]] = []
    for start, end in spans:
        if blocks and end - blocks[-1][0] <= max_block:
            blocks[-1][1] = max(blocks[-1][1], end)
        else:
            blocks.append([start, end])
    return [(s, e - s) for s, e in blocks]


def decode_blocks(
    defs: list[RegisterDef], blocks: list[tuple[int, list[int]]]
) -> dict[str, float | int]:
    """Decode all registers from the (start_address, words) blocks that were read."""
    out: dict[str, float | int] = {}
    for rd in defs:
        for start, words in blocks:
            if start <= rd.address and rd.address + rd.count <= start + len(words):
                i = rd.address - start
                out[rd.name] = decode_one(rd, words[i : i + rd.count])
                break
        else:
            raise ValueError(f"register {rd.name!r} (addr {rd.address}) not covered by read")
    return out
