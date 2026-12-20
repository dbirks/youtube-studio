"""HTTP routes for voices: the list, per-voice samples, and the default.

- ``GET /api/voices`` — models and voices the inference server really offers,
  the default marked, plus a clear 503 error state when the endpoint is
  unreachable or unconfigured.
- ``GET /api/voices/sample?model=&voice=`` — the fixed sample sentence with
  the glossary applied, synthesized once on request and stored
  content-addressed; served from storage with Range support. Only a voice
  from the catalog can be sampled (422 otherwise).
- ``POST /api/voices/default`` ``{model, voice}`` — makes a listed voice the
  default through the existing voices setting (422 for anything unlisted).

The inference API key (LLMC_API_KEY) never appears in a response, log or
error here; endpoint failures answer with static, plain-words messages.
"""

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core.media import range_file_response
from studio.core.services import voices as voices_service
from studio.core.services.voices import VOICE_CATALOG
from studio.db import session_scope
from studio.errors import ApiError
from studio.voice import audio
from studio.voice.client import InferenceError

router = APIRouter(prefix="/api")


class VoiceDefaultRequest(BaseModel):
    model: str
    voice: str


async def get_session_dep(request: Request):
    async for session in session_scope(request.app.state.session_factory):
        yield session


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


# Module-level Depends singletons (the repo lints B008; pyproject is owned by
# another slice, so this file avoids the per-file-ignore route).
SessionDep = Depends(get_session_dep, scope="function")
SettingsDep = Depends(get_settings_dep)


def _check_listed(model: str, voice: str) -> None:
    voices = VOICE_CATALOG.get(model)
    if voices is None or voice not in voices:
        raise ApiError(
            422,
            "unknown_voice",
            f"{model}/{voice} is not one of the studio's voices.",
        )


@router.get("/voices")
async def get_voices(
    session: AsyncSession = SessionDep,
    app_settings: Settings = SettingsDep,
) -> dict[str, Any]:
    return await voices_service.list_voices(session, app_settings)


@router.get("/voices/sample")
async def get_voice_sample(
    request: Request,
    model: str = Query(...),
    voice: str = Query(...),
    session: AsyncSession = SessionDep,
    app_settings: Settings = SettingsDep,
):
    _check_listed(model, voice)
    base_url, api_key = await voices_service.resolve_endpoint(session, app_settings)
    if not base_url:
        raise ApiError(
            503,
            "inference_unconfigured",
            "The inference endpoint is not configured, so samples cannot be made.",
        )
    glossary = voices_service.sample_glossary(
        await voices_service.voices_glossary_overrides(session)
    )
    client = voices_service.build_inference_client(base_url, api_key, app_settings)
    try:
        path, _created = await voices_service.ensure_sample(
            client, app_settings.media_dir, model, voice, glossary
        )
    except InferenceError as exc:
        raise ApiError(
            503,
            "inference_unreachable",
            "The inference server could not be reached, so the sample could not be made right now.",
        ) from exc
    except audio.AudioError as exc:
        raise ApiError(502, "sample_failed", f"The sample could not be decoded: {exc}") from exc
    finally:
        await client.aclose()
    return range_file_response(path, "audio/wav", request.headers.get("range"))


@router.post("/voices/default")
async def post_voice_default(
    body: VoiceDefaultRequest,
    session: AsyncSession = SessionDep,
    app_settings: Settings = SettingsDep,
) -> dict[str, Any]:
    return await voices_service.make_default(session, app_settings, body.model, body.voice)
