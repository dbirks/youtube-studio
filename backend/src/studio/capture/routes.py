"""HTTP layer for capture endpoints. Thin on purpose: all logic is in service.py."""

import hashlib
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from studio.capture import service
from studio.capture.runner import FinalizeRunner
from studio.capture.storage import ChunkStorage
from studio.config import Settings
from studio.errors import ApiError
from studio.models import CAPTURE_KINDS, EVENT_TYPES

router = APIRouter(prefix="/api/captures")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_storage(request: Request) -> ChunkStorage:
    return request.app.state.storage


def get_runner(request: Request) -> FinalizeRunner:
    return request.app.state.finalize_runner


async def get_session(request: Request):
    async with request.app.state.session_factory() as session:
        yield session


class EventIn(BaseModel):
    client_seq: int = Field(ge=0)
    at_ms: int = Field(ge=0)
    type: str
    payload: dict[str, Any]


class EventsRequest(BaseModel):
    events: list[EventIn] = Field(default_factory=list)


class FinalizeRequest(BaseModel):
    last_seq: int = Field(ge=0)
    accept_gaps: bool = False


def _parse_datetime(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(422, "validation_error", f"{field} must be an RFC3339 timestamp") from None
    return parsed


@router.post("", status_code=201)
async def create_capture(
    request: Request,
    body: dict[str, Any],
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
):
    try:
        client_id = uuid.UUID(str(body.get("client_id")))
    except (ValueError, TypeError, AttributeError):
        raise ApiError(422, "validation_error", "client_id must be a uuid") from None
    kind = body.get("kind")
    if kind not in CAPTURE_KINDS:
        raise ApiError(422, "validation_error", "kind must be one of: " + ", ".join(CAPTURE_KINDS))
    mime_type = body.get("mime_type")
    if not isinstance(mime_type, str) or not mime_type:
        raise ApiError(422, "validation_error", "mime_type is required")
    started_at = _parse_datetime(str(body.get("started_at")), "started_at")
    device_label = body.get("device_label")
    if device_label is not None and not isinstance(device_label, str):
        raise ApiError(422, "validation_error", "device_label must be a string")
    payload = {
        "client_id": client_id,
        "kind": kind,
        "mime_type": mime_type,
        "device_label": device_label,
        "started_at": started_at,
    }
    capture, created = await service.create_capture(session, settings, payload)
    return JSONResponse(status_code=201 if created else 200, content=capture)


@router.get("")
async def list_captures(
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    state: str | None = Query(default=None),
    interrupted: bool | None = Query(default=None),
):
    captures = await service.list_captures(session, settings, state, interrupted)
    return {"captures": captures}


@router.get("/{capture_id}")
async def get_capture(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
):
    return await service.get_capture(session, settings, capture_id)


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            raise ApiError(422, "validation_error", "invalid Content-Length header") from None
        if declared > max_bytes:
            raise ApiError(
                413,
                "chunk_too_large",
                f"chunk exceeds the maximum of {max_bytes} bytes",
                max_bytes=max_bytes,
            )
    parts: list[bytes] = []
    total = 0
    async for piece in request.stream():
        parts.append(piece)
        total += len(piece)
        if total > max_bytes:
            raise ApiError(
                413,
                "chunk_too_large",
                f"chunk exceeds the maximum of {max_bytes} bytes",
                max_bytes=max_bytes,
            )
    return b"".join(parts)


def _validated_sha256_header(request: Request) -> str:
    raw = request.headers.get("x-chunk-sha256")
    if raw is None:
        raise ApiError(422, "missing_hash", "X-Chunk-Sha256 header is required")
    value = raw.strip().lower()
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ApiError(422, "invalid_hash", "X-Chunk-Sha256 must be 64 hexadecimal characters")
    return value


def _int_header(request: Request, name: str, default: int) -> int:
    raw = request.headers.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(422, "validation_error", f"{name} must be an integer") from None
    if value < 0:
        raise ApiError(422, "validation_error", f"{name} must not be negative")
    return value


def _optional_int_header(request: Request, name: str) -> int | None:
    raw = request.headers.get(name)
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(422, "validation_error", f"{name} must be an integer") from None
    if value < 0:
        raise ApiError(422, "validation_error", f"{name} must not be negative")
    return value


@router.put("/{capture_id}/chunks/{seq}")
async def put_chunk(
    request: Request,
    capture_id: uuid.UUID,
    seq: int = Path(ge=0),
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    storage: ChunkStorage = Depends(get_storage),
):
    body = await _read_bounded_body(request, settings.max_chunk_bytes)
    if not body:
        raise ApiError(422, "empty_body", "chunk body is empty")
    expected_sha = _validated_sha256_header(request)
    actual_sha = hashlib.sha256(body).hexdigest()
    if actual_sha != expected_sha:
        raise ApiError(
            422,
            "hash_mismatch",
            "chunk body does not match X-Chunk-Sha256",
            seq=seq,
            provided_sha256=expected_sha,
        )
    result = await service.put_chunk(
        session,
        storage,
        capture_id,
        seq,
        body,
        sha256=expected_sha,
        segment=_int_header(request, "X-Chunk-Segment", 0),
        start_ms=_int_header(request, "X-Chunk-Start-Ms", 0),
        duration_ms=_int_header(request, "X-Chunk-Duration-Ms", 0),
        speech_ms=_optional_int_header(request, "X-Chunk-Speech-Ms"),
    )
    return result


@router.post("/{capture_id}/events")
async def add_events(
    capture_id: uuid.UUID,
    body: EventsRequest,
    session: AsyncSession = Depends(get_session, scope="function"),
):
    events = [
        {
            "client_seq": event.client_seq,
            "at_ms": event.at_ms,
            "type": event.type,
            "payload": event.payload,
        }
        for event in body.events
    ]
    for event in events:
        if event["type"] not in EVENT_TYPES:
            raise ApiError(
                422, "validation_error", "event type must be one of: " + ", ".join(EVENT_TYPES)
            )
    return await service.add_events(session, capture_id, events)


@router.post("/{capture_id}/finalize")
async def finalize(
    capture_id: uuid.UUID,
    body: FinalizeRequest,
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    runner: FinalizeRunner = Depends(get_runner),
):
    return await service.finalize(
        session, settings, runner, capture_id, body.last_seq, accept_gaps=body.accept_gaps
    )


@router.post("/{capture_id}/discard")
async def discard(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
):
    return await service.discard_capture(session, settings, capture_id)


@router.delete("/{capture_id}/audio", status_code=204)
async def purge_audio(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    storage: ChunkStorage = Depends(get_storage),
):
    await service.purge_audio(session, storage, capture_id)
    return Response(status_code=204)


@router.get("/{capture_id}/audio")
async def get_audio(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    storage: ChunkStorage = Depends(get_storage),
):
    path = await service.resolve_audio_path(session, storage, capture_id)
    return FileResponse(path, media_type="audio/ogg")
