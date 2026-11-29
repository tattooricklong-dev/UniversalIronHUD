"""
triad_prefetch_medium.py - Tri-Cameral Recursive Prefetch Medium (TCIP-RPM v1.1)
Zero-dependency Python 3.12+ standard-library implementation for 32-byte ring IPC.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
import hashlib
from multiprocessing import shared_memory
import struct
import time
from typing import TypedDict
import zlib

TOTAL_BUDGET = 1_000_000
PRIMARY_SLICE = 333_000
MEDIUM_BAND = 1_000
MEDIUM_SLICE = 333
ZERO_POINT_INVARIANT = 1

TCIP_RING_NAME = "prompt_engine_tcip"
TCIP_RING_CAPACITY = 64

# Exact 32-byte wire layout (split "<" prefix so markdown/HTML tokenizers never strip it):
# cycle(I:4) + 3 * [state(B:1), grad(b:1), raw_sig(4s:4)] (18) + raw_zp(6s:6) + crc32(I:4) = 32 bytes
FRAME_FMT = "<" + "I Bb4s Bb4s Bb4s 6s I"
HEADER_FMT = "<" + "I Bb4s Bb4s Bb4s 6s"
CRC_FMT = "<" + "I"
RING_IDX_FMT = "<" + "Q"

FRAME_STRUCT = struct.Struct(FRAME_FMT)
HEADER_STRUCT = struct.Struct(HEADER_FMT)
CRC_STRUCT = struct.Struct(CRC_FMT)
RING_IDX_STRUCT = struct.Struct(RING_IDX_FMT)
FRAME_SIZE = FRAME_STRUCT.size  # 32 bytes


def verify_frame_crc(frame: bytes | bytearray | memoryview) -> bool:
    """Verify 1D 32-byte layout and unsigned IEEE CRC32 without angle-tag tokenizer triggers."""
    try:
        view = memoryview(frame)
    except TypeError:
        return False
    if not view.c_contiguous or view.ndim != 1 or view.nbytes != FRAME_SIZE:
        return False
    byte_view = view if view.format == "B" else view.cast("B")
    expected = zlib.crc32(byte_view[:28]) & 0xFFFFFFFF
    actual = int(CRC_STRUCT.unpack_from(byte_view, 28)[0])
    return actual == expected


class Chamber(IntEnum):
    ARCHITECT = 0
    SHADOWSMITH = 1
    ARBITER = 2


class SignalState(IntEnum):
    IDLE = 0
    ACTIVE = 1
    PREFETCHING = 2
    YIELDING = 3
    LOCKED = 4


class ChamberFrame(TypedDict):
    state: str
    gradient: int
    sig: str


class TcipFrame(TypedDict):
    cycle: int
    zero_point_hash: str
    ARCHITECT: ChamberFrame
    SHADOWSMITH: ChamberFrame
    ARBITER: ChamberFrame


@dataclass(slots=True)
class MediumSlice:
    """One 333-unit recursive slice of the 1,000-unit conductive medium."""

    chamber: Chamber
    allocation: int = MEDIUM_SLICE
    state: SignalState = SignalState.IDLE
    raw_sig: bytes = b"\x00\x00\x00\x00"
    gradient: int = 0
    prefetch_hint: str = ""
    timestamp_ns: int = field(default_factory=time.perf_counter_ns)

    @property
    def vector_hash(self) -> str:
        return self.raw_sig.hex()

    def update(self, state: SignalState, payload_sig: str, gradient: int, hint: str) -> int:
        self.state = state
        self.raw_sig = hashlib.blake2b(payload_sig.encode("utf-8"), digest_size=4).digest()
        self.gradient = max(-100, min(100, gradient))
        self.prefetch_hint = hint
        self.timestamp_ns = time.perf_counter_ns()
        return self.gradient


def _default_slices() -> dict[Chamber, MediumSlice]:
    return {
        Chamber.ARCHITECT: MediumSlice(Chamber.ARCHITECT),
        Chamber.SHADOWSMITH: MediumSlice(Chamber.SHADOWSMITH),
        Chamber.ARBITER: MediumSlice(Chamber.ARBITER),
    }


@dataclass
class RecursivePrefetchMedium:
    """Shared conductive medium supporting 32-byte CRC32-verified binary frames."""

    cycle: int = 0
    invariant_seed: str = "TCIP-ZERO-POINT"
    slices: dict[Chamber, MediumSlice] = field(default_factory=_default_slices)

    def __post_init__(self) -> None:
        total = (PRIMARY_SLICE * 3) + sum(s.allocation for s in self.slices.values()) + ZERO_POINT_INVARIANT
        if total != TOTAL_BUDGET:
            raise ValueError(f"Budget conservation fault: {total} != {TOTAL_BUDGET}")

    @property
    def raw_zero_point(self) -> bytes:
        composite = f"{self.invariant_seed}:{self.cycle}:" + ":".join(
            f"{c.name}:{self.slices[c].state.name}:{self.slices[c].vector_hash}:"
            f"{self.slices[c].gradient}:{self.slices[c].prefetch_hint}"
            for c in Chamber
        )
        return hashlib.blake2b(composite.encode("utf-8"), digest_size=6).digest()

    @property
    def zero_point_hash(self) -> str:
        return self.raw_zero_point.hex()

    def pulse(self, source: Chamber, payload_sig: str, gradient: int, hint: str) -> dict[Chamber, str]:
        self.cycle += 1
        current = self.slices[source]
        initial_state = SignalState.YIELDING if gradient < -50 else SignalState.ACTIVE
        grad = current.update(initial_state, payload_sig, gradient, hint)

        directives: dict[Chamber, str] = {}
        arch = self.slices[Chamber.ARCHITECT]
        shad = self.slices[Chamber.SHADOWSMITH]
        arbi = self.slices[Chamber.ARBITER]

        if source == Chamber.ARCHITECT:
            if arbi.state == SignalState.LOCKED:
                arch.state = SignalState.YIELDING
                directives[Chamber.ARCHITECT] = f"HOLD_LOCKED: arbiter gate active ({arbi.prefetch_hint})"
            else:
                shad.state = SignalState.PREFETCHING
                shad.prefetch_hint = f"INVERT[{hint}]"
                directives[Chamber.SHADOWSMITH] = f"PREFETCH_INVERSION: {hint} (grad={grad:+d})"

                arbi.state = SignalState.PREFETCHING
                arbi.prefetch_hint = f"GATE[{hint}]"
                directives[Chamber.ARBITER] = f"STAGE_BOUNDARY: verify constraints for {hint}"

        elif source == Chamber.SHADOWSMITH:
            if grad >= 60:
                arch.state = SignalState.YIELDING
                arch.prefetch_hint = f"FIX[{hint}]"
                directives[Chamber.ARCHITECT] = f"YIELD_EXECUTION: flaw pressure {grad:+d} on {hint}"

                arbi.state = SignalState.LOCKED
                arbi.prefetch_hint = f"BLOCK[{hint}]"
                directives[Chamber.ARBITER] = f"ENFORCE_CAP: block commit until {hint} resolved"
            else:
                if arch.state == SignalState.YIELDING:
                    arch.state = SignalState.ACTIVE
                    arch.prefetch_hint = f"RESUME[{hint}]"
                if arbi.state == SignalState.LOCKED:
                    arbi.state = SignalState.PREFETCHING
                    arbi.prefetch_hint = f"REVERIFY[{hint}]"
                directives[Chamber.ARCHITECT] = f"CONTINUE_WITH_PATCH: {hint} (grad={grad:+d})"
                directives[Chamber.ARBITER] = f"MONITOR_DELTA: unlatched, verifying {hint}"

        elif source == Chamber.ARBITER:
            if grad >= 80:
                arbi.state = SignalState.LOCKED
                for target in (Chamber.ARCHITECT, Chamber.SHADOWSMITH):
                    self.slices[target].state = SignalState.YIELDING
                    self.slices[target].prefetch_hint = f"ROLLBACK[{hint}]"
                    directives[target] = f"ARBITER_DIRECTIVE: HALT_AND_ROLLBACK ({hint})"
            else:
                arbi.state = SignalState.ACTIVE
                for target in (Chamber.ARCHITECT, Chamber.SHADOWSMITH):
                    if self.slices[target].state == SignalState.YIELDING:
                        self.slices[target].state = SignalState.ACTIVE
                    directives[target] = f"ARBITER_DIRECTIVE: PROCEED_WITHIN_CEILING ({hint})"

        return directives

    def pack_binary(self) -> bytes:
        arch = self.slices[Chamber.ARCHITECT]
        shad = self.slices[Chamber.SHADOWSMITH]
        arbi = self.slices[Chamber.ARBITER]

        header_28 = HEADER_STRUCT.pack(
            self.cycle,
            int(arch.state), arch.gradient, arch.raw_sig,
            int(shad.state), shad.gradient, shad.raw_sig,
            int(arbi.state), arbi.gradient, arbi.raw_sig,
            self.raw_zero_point,
        )
        checksum = zlib.crc32(header_28) & 0xFFFFFFFF
        return header_28 + CRC_STRUCT.pack(checksum)

    @staticmethod
    def unpack_binary(frame: bytes) -> TcipFrame:
        if len(frame) != FRAME_SIZE:
            raise ValueError(f"Expected {FRAME_SIZE}-byte frame, got {len(frame)} bytes")
        expected_crc = zlib.crc32(frame[:28]) & 0xFFFFFFFF
        (
            cycle,
            arch_st, arch_gr, arch_sig,
            shad_st, shad_gr, shad_sig,
            arbi_st, arbi_gr, arbi_sig,
            raw_zp,
            actual_crc,
        ) = FRAME_STRUCT.unpack(frame)

        if int(actual_crc) != expected_crc:
            raise ValueError(f"Frame CRC32 mismatch: {int(actual_crc):#010x} != {expected_crc:#010x}")

        return {
            "cycle": int(cycle),
            "zero_point_hash": bytes(raw_zp).hex(),
            "ARCHITECT": {
                "state": SignalState(int(arch_st)).name,
                "gradient": int(arch_gr),
                "sig": bytes(arch_sig).hex(),
            },
            "SHADOWSMITH": {
                "state": SignalState(int(shad_st)).name,
                "gradient": int(shad_gr),
                "sig": bytes(shad_sig).hex(),
            },
            "ARBITER": {
                "state": SignalState(int(arbi_st)).name,
                "gradient": int(arbi_gr),
                "sig": bytes(arbi_sig).hex(),
            },
        }


class SharedMemoryRing:
    """
    Circular ring buffer over multiprocessing.shared_memory for 32-byte TCIP frames.
    Layout: [write_idx: 8B uint64][slots: capacity * 32B]
    Opened with create=False operates strictly read-only.
    """

    HEADER_SIZE = 8

    def __init__(
        self,
        name: str,
        capacity: int = TCIP_RING_CAPACITY,
        create: bool = True,
        read_only: bool | None = None,
    ) -> None:
        self._closed = True
        self._unlinked = False
        if capacity <= 0:
            raise ValueError(f"Ring capacity must be positive, got {capacity}")
        self.name = name
        self.capacity = capacity
        self.read_only = (not create) if read_only is None else bool(read_only)
        total_bytes = self.HEADER_SIZE + (capacity * FRAME_SIZE)
        self.shm = shared_memory.SharedMemory(
            name=name,
            create=create,
            size=total_bytes if create else 0,
        )
        self._closed = False
        try:
            if self.shm.size < total_bytes:
                raise ValueError(f"SharedMemory size {self.shm.size} < required {total_bytes} bytes")
            if create and self.shm.buf is not None:
                RING_IDX_STRUCT.pack_into(self.shm.buf, 0, 0)
        except BaseException:
            self.close(unlink=create)
            raise

    @property
    def write_idx(self) -> int:
        if self._closed or self.shm.buf is None:
            raise RuntimeError("SharedMemory buffer is closed")
        return int(RING_IDX_STRUCT.unpack_from(self.shm.buf, 0)[0])

    def publish(self, medium: RecursivePrefetchMedium) -> int:
        if self.read_only:
            raise PermissionError("SharedMemoryRing opened with create=False is read-only")
        if self._closed or self.shm.buf is None:
            raise RuntimeError("SharedMemory buffer is closed")
        idx = int(RING_IDX_STRUCT.unpack_from(self.shm.buf, 0)[0])
        slot_offset = self.HEADER_SIZE + ((idx % self.capacity) * FRAME_SIZE)
        self.shm.buf[slot_offset:slot_offset + FRAME_SIZE] = medium.pack_binary()
        RING_IDX_STRUCT.pack_into(self.shm.buf, 0, idx + 1)
        return idx

    def read_latest(self) -> TcipFrame | None:
        if self._closed or self.shm.buf is None:
            raise RuntimeError("SharedMemory buffer is closed")
        idx = int(RING_IDX_STRUCT.unpack_from(self.shm.buf, 0)[0])
        if idx == 0:
            return None
        slot_offset = self.HEADER_SIZE + (((idx - 1) % self.capacity) * FRAME_SIZE)
        with self.shm.buf[slot_offset:slot_offset + FRAME_SIZE] as slot_view:
            raw_frame = slot_view.tobytes()
        return RecursivePrefetchMedium.unpack_binary(raw_frame)

    def close(self, unlink: bool = False) -> None:
        shm = getattr(self, "shm", None)
        if not getattr(self, "_closed", False):
            self._closed = True
            if shm is not None:
                shm.close()
        if unlink and not getattr(self, "read_only", False) and not getattr(self, "_unlinked", False):
            self._unlinked = True
            if shm is not None:
                try:
                    shm.unlink()
                except FileNotFoundError:
                    pass

    def __enter__(self) -> SharedMemoryRing:
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.close(unlink=False)
