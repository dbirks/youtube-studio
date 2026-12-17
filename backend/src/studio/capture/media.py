"""Container sniffing, seq-ordered decode run grouping, and gap header extraction."""

from dataclasses import dataclass
from pathlib import Path

_EBML_MAGIC = b"\x1a\x45\xdf\xa3"
_WEBM_CLUSTER_ID = b"\x1f\x43\xb6\x75"
_HEADER_SCAN_LIMIT = 2 * 1024 * 1024


@dataclass(frozen=True)
class ChunkRef:
    seq: int
    segment: int
    duration_ms: int
    size_bytes: int
    path: Path


@dataclass(frozen=True)
class DecodeSubRun:
    chunks: tuple[ChunkRef, ...]
    prefix_header: bytes | None
    expected_ms: int


def sniff_container(head: bytes) -> str | None:
    """Identify a container header at the start of a chunk."""
    if head.startswith(_EBML_MAGIC):
        return "webm"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "mp4"
    return None


def extract_webm_header(buf: bytes) -> bytes | None:
    """Extract EBML + Segment/Tracks header before the first Matroska Cluster."""
    if not buf.startswith(_EBML_MAGIC):
        return None
    cluster_pos = buf.find(_WEBM_CLUSTER_ID, len(_EBML_MAGIC))
    if cluster_pos > 0:
        return buf[:cluster_pos]
    if len(buf) <= 64 * 1024:
        return buf
    return None


def extract_mp4_init_header(buf: bytes) -> bytes | None:
    """Extract ftyp + moov initialization boxes before the first moof box."""
    if len(buf) < 8 or buf[4:8] != b"ftyp":
        return None
    offset = 0
    saw_moov = False
    while offset + 8 <= len(buf):
        size = int.from_bytes(buf[offset : offset + 4], "big")
        box_type = buf[offset + 4 : offset + 8]
        if box_type == b"moof":
            return buf[:offset] if saw_moov and offset > 0 else None
        if box_type == b"mdat":
            return None
        if box_type == b"moov":
            saw_moov = True
        if size == 0:
            break
        if size == 1:
            if offset + 16 > len(buf):
                break
            size = int.from_bytes(buf[offset + 8 : offset + 16], "big")
        if size < 8:
            break
        offset += size
    return None


def _read_prefix(path: Path, limit: int) -> bytes:
    with open(path, "rb") as handle:
        return handle.read(limit)


def _read_run_head(chunks: list[ChunkRef], limit: int = _HEADER_SCAN_LIMIT) -> bytes:
    parts: list[bytes] = []
    remaining = limit
    for chunk in chunks:
        if remaining <= 0:
            break
        piece = _read_prefix(chunk.path, remaining)
        parts.append(piece)
        remaining -= len(piece)
    return b"".join(parts)


def _extract_run_header(first_subrun: list[ChunkRef], container: str | None) -> bytes | None:
    if container is None:
        return None
    buf = _read_run_head(first_subrun)
    if container == "webm":
        return extract_webm_header(buf)
    if container == "mp4":
        return extract_mp4_init_header(buf)
    return None


def build_decode_runs(chunks: list[ChunkRef]) -> list[DecodeSubRun]:
    """Group chunks ordered by seq into decode sub-runs with gap header recovery.

    A new logical run starts whenever ``segment`` changes or a chunk begins with
    its own container header (EBML or MP4 ``ftyp``). Within a logical run, a
    ``seq`` gap splits into a new sub-run prefixed with the run's init header.
    """
    ordered = sorted(chunks, key=lambda item: item.seq)
    if not ordered:
        return []

    prefixes = [_read_prefix(chunk.path, 16) for chunk in ordered]
    logical_runs: list[tuple[str | None, list[ChunkRef]]] = []
    current: list[ChunkRef] = []
    current_container: str | None = None

    for idx, chunk in enumerate(ordered):
        container = sniff_container(prefixes[idx])
        if idx == 0 or chunk.segment != ordered[idx - 1].segment or container is not None:
            if current:
                logical_runs.append((current_container, current))
            current = [chunk]
            current_container = container
        else:
            current.append(chunk)
    if current:
        logical_runs.append((current_container, current))

    sub_runs: list[DecodeSubRun] = []
    for container, run_chunks in logical_runs:
        contiguous_groups: list[list[ChunkRef]] = []
        group: list[ChunkRef] = []
        for chunk in run_chunks:
            if not group or chunk.seq == group[-1].seq + 1:
                group.append(chunk)
            else:
                contiguous_groups.append(group)
                group = [chunk]
        if group:
            contiguous_groups.append(group)

        run_header: bytes | None = None
        if len(contiguous_groups) > 1:
            run_header = _extract_run_header(contiguous_groups[0], container)

        for sub_idx, sub_group in enumerate(contiguous_groups):
            sub_runs.append(
                DecodeSubRun(
                    chunks=tuple(sub_group),
                    prefix_header=run_header if sub_idx > 0 else None,
                    expected_ms=sum(c.duration_ms for c in sub_group),
                )
            )

    return sub_runs
