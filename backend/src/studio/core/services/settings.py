"""Settings service: section validation and strict secret masking."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core.models import SETTING_SECTIONS, Setting
from studio.core.services.serializers import opt_rfc3339
from studio.errors import ApiError

_SECTION_SECRET_KEYS: dict[str, tuple[str, ...]] = {
    "voices": (),
    "models": ("inference_api_key",),
    "proactive": (),
    "limits": (),
    "channel": ("youtube_oauth_token",),
}


def _default_data(section: str, app_settings: Settings) -> dict[str, Any]:
    if section == "voices":
        return {
            "default_model": app_settings.tts_model,
            "default_voice": app_settings.tts_voice,
            "sample_rate": app_settings.tts_sample_rate,
            "pause_s": app_settings.tts_pause_s,
            "glossary": {},
        }
    if section == "models":
        return {
            "inference_base_url": app_settings.inference_base_url or "",
            "asr_model": app_settings.asr_model,
            "asr_word_model": app_settings.asr_word_model,
        }
    if section == "proactive":
        return {"enabled": False, "cadence_minutes": 60, "max_ideas_per_day": 3}
    if section == "limits":
        return {
            "max_concurrent_tasks": 3,
            "max_depth": 2,
            "silence_warning_s": 8,
            "silence_autopause_s": 30,
            "max_chunk_bytes": app_settings.max_chunk_bytes,
        }
    if section == "channel":
        return {
            "channel_id": "",
            "channel_title": "",
            "default_visibility": "private",
            "description_footer": "",
            "default_playlists": [],
        }
    return {}


def _validate_section(section: str) -> None:
    if section not in SETTING_SECTIONS:
        raise ApiError(404, "not_found", f"unknown settings section: {section}", section=section)


def _masked_secrets(
    section: str,
    stored_secrets: dict[str, Any],
    app_settings: Settings,
) -> dict[str, dict[str, bool]]:
    result: dict[str, dict[str, bool]] = {}
    keys = set(_SECTION_SECRET_KEYS.get(section, ())) | set(stored_secrets.keys())
    for key in sorted(keys):
        val = stored_secrets.get(key)
        configured = bool(isinstance(val, str) and val.strip())
        if (
            not configured
            and section == "models"
            and key == "inference_api_key"
            and app_settings.inference_api_key is not None
        ):
            configured = bool(app_settings.inference_api_key.get_secret_value())
        result[key] = {"configured": configured}
    return result


async def get_setting(
    session: AsyncSession,
    app_settings: Settings,
    section: str,
) -> dict:
    _validate_section(section)
    row = (
        await session.execute(select(Setting).where(Setting.section == section))
    ).scalar_one_or_none()
    data = _default_data(section, app_settings)
    stored_secrets: dict[str, Any] = {}
    updated_at = None
    if row is not None:
        data.update(row.data or {})
        stored_secrets = dict(row.secrets or {})
        updated_at = opt_rfc3339(row.updated_at)
    return {
        "section": section,
        "data": data,
        "secrets": _masked_secrets(section, stored_secrets, app_settings),
        "updated_at": updated_at,
    }


async def put_setting(
    session: AsyncSession,
    app_settings: Settings,
    section: str,
    body: dict[str, Any],
) -> dict:
    _validate_section(section)
    if not isinstance(body, dict):
        raise ApiError(422, "validation_error", "settings body must be a JSON object")

    row = (
        await session.execute(select(Setting).where(Setting.section == section).with_for_update())
    ).scalar_one_or_none()

    now = datetime.now(UTC)
    existing_data = _default_data(section, app_settings)
    existing_secrets: dict[str, Any] = {}
    if row is not None:
        existing_data.update(row.data or {})
        existing_secrets = dict(row.secrets or {})

    if "data" in body:
        if not isinstance(body["data"], dict):
            raise ApiError(422, "validation_error", "data must be an object")
        incoming_data = body["data"]
    else:
        incoming_data = {k: v for k, v in body.items() if k != "secrets"}

    for key in _SECTION_SECRET_KEYS.get(section, ()):
        incoming_data.pop(key, None)

    merged_data = {**existing_data, **incoming_data}

    incoming_secrets = body.get("secrets")
    if incoming_secrets is not None:
        if not isinstance(incoming_secrets, dict):
            raise ApiError(422, "validation_error", "secrets must be an object")
        for key, value in incoming_secrets.items():
            if isinstance(value, dict):
                # Ignore echoed masked status {"configured": bool}.
                continue
            if value is None or value == "":
                existing_secrets.pop(key, None)
            elif isinstance(value, str):
                existing_secrets[key] = value
            else:
                raise ApiError(422, "validation_error", f"secret {key} must be a string or null")

    if row is None:
        row = Setting(
            section=section,
            data=merged_data,
            secrets=existing_secrets,
            updated_at=now,
        )
        session.add(row)
    else:
        row.data = merged_data
        row.secrets = existing_secrets
        row.updated_at = now
    await session.flush()

    return {
        "section": section,
        "data": merged_data,
        "secrets": _masked_secrets(section, existing_secrets, app_settings),
        "updated_at": opt_rfc3339(row.updated_at),
    }
