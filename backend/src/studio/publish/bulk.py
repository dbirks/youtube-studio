"""Previewable bulk metadata edits (docs/publishing.md "Bulk operations").

``prepare`` builds a per-video before/after change set with a digest the
owner approves; ``apply`` re-fetches each video just before writing, skips
it if it changed since the preview, and sends the *whole* merged snippet
part (videos.update clears omitted properties in an included part, so a
partial snippet would wipe tags/description). Failures are reported per
video and can be retried without touching successful ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .client import YouTubeClient
from .errors import PublishError
from .intent import canonical_json, sha256_hex
from .validate import validate_metadata

#: Operations supported by prepare(); they apply to the description text.
BULK_OPERATIONS = ("append", "prepend", "replace")

#: Every writable snippet field, compared between preview and re-fetch: a
#: difference in any of them (including defaultAudioLanguage, which a
#: whole-part update resets unless sent) means the video changed since the
#: owner saw the diff.
_COMPARED_FIELDS = (
    "title",
    "description",
    "tags",
    "categoryId",
    "defaultLanguage",
    "defaultAudioLanguage",
)


@dataclass(frozen=True, slots=True)
class BulkChange:
    video_id: str
    before: dict[str, Any]  # snippet snapshot at preview time
    after: dict[str, Any]  # intended snippet after the edit


@dataclass(frozen=True, slots=True)
class BulkPlan:
    operation: str
    text: str
    changes: tuple[BulkChange, ...]

    def digest(self) -> str:
        return sha256_hex(
            canonical_json(
                {
                    "operation": self.operation,
                    "text": self.text,
                    "changes": [
                        {"video_id": c.video_id, "before": c.before, "after": c.after}
                        for c in self.changes
                    ],
                }
            )
        )


@dataclass(frozen=True, slots=True)
class BulkResult:
    video_id: str
    outcome: str  # "ok" | "skipped_changed" | "failed"
    detail: str = ""


@dataclass(frozen=True, slots=True)
class BulkReport:
    plan_digest: str
    results: tuple[BulkResult, ...]

    @property
    def ok(self) -> tuple[BulkResult, ...]:
        return tuple(r for r in self.results if r.outcome == "ok")

    @property
    def failed(self) -> tuple[BulkResult, ...]:
        return tuple(r for r in self.results if r.outcome == "failed")

    @property
    def skipped(self) -> tuple[BulkResult, ...]:
        return tuple(r for r in self.results if r.outcome == "skipped_changed")


def _snippet_of(video: dict[str, Any]) -> dict[str, Any]:
    raw = video.get("snippet")
    snippet: dict[str, Any] = raw if isinstance(raw, dict) else {}
    return {
        "title": snippet.get("title"),
        "description": snippet.get("description"),
        "tags": list(snippet.get("tags") or []),
        "categoryId": snippet.get("categoryId"),
        "defaultLanguage": snippet.get("defaultLanguage"),
        "defaultAudioLanguage": snippet.get("defaultAudioLanguage"),
    }


def _apply_text(operation: str, current: str | None, text: str) -> str:
    current = current or ""
    if operation == "append":
        return f"{current}{text}"
    if operation == "prepend":
        return f"{text}{current}"
    if operation == "replace":
        return text
    raise ValueError(f"unknown bulk operation {operation!r}")


def prepare(videos: list[dict[str, Any]], operation: str, text: str) -> BulkPlan:
    """Build the owner-approved change set. Never contacts the API.

    A result that would exceed YouTube's metadata limits is rejected here,
    before the owner approves a plan that could only 400 at apply time.
    """
    if operation not in BULK_OPERATIONS:
        raise ValueError(f"operation must be one of {BULK_OPERATIONS}")
    changes = []
    for video in videos:
        video_id = video.get("id")
        if not video_id:
            raise ValueError("every video being edited needs an id")
        before = _snippet_of(video)
        after = dict(before)
        after["description"] = _apply_text(operation, before.get("description"), text)
        # videos.update requires title and categoryId in every snippet part;
        # the edit result must also stay within YouTube's limits.
        if not after.get("title") or not after.get("categoryId"):
            raise ValueError(
                f"video {video_id}: snippet.title and snippet.categoryId are "
                "required and must survive the edit"
            )
        validate_metadata(after["title"], after["description"], after["tags"])
        changes.append(BulkChange(video_id=str(video_id), before=before, after=after))
    return BulkPlan(operation=operation, text=text, changes=tuple(changes))


def _changed_since_preview(current: dict[str, Any], before: dict[str, Any]) -> bool:
    return any(current.get(field) != before.get(field) for field in _COMPARED_FIELDS)


def _update_body(video_id: str, after: dict[str, Any]) -> dict[str, Any]:
    """Whole snippet part: title and categoryId are mandatory on update and
    every other property we want to keep must be sent explicitly."""
    snippet: dict[str, Any] = {
        "title": after["title"],
        "description": after["description"],
        "tags": list(after.get("tags") or []),
        "categoryId": after["categoryId"],
    }
    # Every writable property we know about must be sent explicitly: an
    # omitted one is cleared or reset by videos.update (defaultAudioLanguage
    # resets to "en-US"); defaultLanguage is preserved but sending it keeps
    # the stored value byte-identical.
    if after.get("defaultLanguage"):
        snippet["defaultLanguage"] = after["defaultLanguage"]
    if after.get("defaultAudioLanguage"):
        snippet["defaultAudioLanguage"] = after["defaultAudioLanguage"]
    return {"id": video_id, "snippet": snippet}


#: videos.update resets an omitted defaultAudioLanguage to "en-US" (research
#: doc §3), so a video that started with no audio language reads back as
#: "en-US" after the edit landed; there None and "en-US" are the same
#: effective value (review finding 14).
_AUDIO_LANGUAGE_RESET = "en-US"


def _effective_audio_language(value: Any) -> Any:
    return _AUDIO_LANGUAGE_RESET if value is None else value


def _already_applied(current: dict[str, Any], change: BulkChange) -> bool:
    """True when every compared field already holds the intended value.

    A retry after a lost response must recognise the edit that already
    landed instead of reporting it as changed-since-preview or re-applying.
    An omitted defaultAudioLanguage is reset to "en-US" by the update
    itself, so None and "en-US" compare equal there; every other field must
    match byte-for-byte.
    """
    for field in _COMPARED_FIELDS:
        current_value = current.get(field)
        intended = change.after.get(field)
        if field == "defaultAudioLanguage":
            current_value = _effective_audio_language(current_value)
            intended = _effective_audio_language(intended)
        if current_value != intended:
            return False
    return True


def _apply_one(client: YouTubeClient, change: BulkChange) -> BulkResult:
    try:
        items = client.videos_list("snippet", id=change.video_id)
    except Exception as exc:  # YouTubeAPIError and transport errors alike
        # One video's error is reported for that video; the rest continue.
        return BulkResult(change.video_id, "failed", str(exc))
    if not items:
        return BulkResult(change.video_id, "failed", "video not found")
    current = _snippet_of(items[0])
    if _already_applied(current, change):
        return BulkResult(change.video_id, "ok")
    if _changed_since_preview(current, change.before):
        return BulkResult(change.video_id, "skipped_changed")
    try:
        client.videos_update(_update_body(change.video_id, change.after), "snippet")
    except Exception as exc:  # YouTubeAPIError and transport errors alike
        # Never include credentials; the message carries status/reason only.
        return BulkResult(change.video_id, "failed", str(exc))
    return BulkResult(change.video_id, "ok")


def apply(plan: BulkPlan, approved_digest: str, client: YouTubeClient) -> BulkReport:
    """Apply an approved plan. The digest binds apply() to the exact diff the
    owner approved; a different plan cannot be applied with this approval."""
    if approved_digest != plan.digest():
        raise PublishError("bulk plan digest does not match the approved digest")
    results = tuple(_apply_one(client, change) for change in plan.changes)
    return BulkReport(plan_digest=plan.digest(), results=results)


def retry_failures(
    report: BulkReport, plan: BulkPlan, approved_digest: str, client: YouTubeClient
) -> BulkReport:
    """Re-run only the videos that failed; successes and skips are untouched."""
    if approved_digest != plan.digest():
        raise PublishError("bulk plan digest does not match the approved digest")
    by_id = {change.video_id: change for change in plan.changes}
    merged: list[BulkResult] = [r for r in report.results if r.outcome != "failed"]
    for result in report.failed:
        change = by_id[result.video_id]
        merged.append(_apply_one(client, change))
    return BulkReport(plan_digest=plan.digest(), results=tuple(merged))
