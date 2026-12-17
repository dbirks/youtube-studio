"""Child-process worker for crash-recovery tests.

Runs one PublishOperation against a fake server URL and persists state in a
JSON store directory, so a run that is SIGKILLed mid-upload can be resumed
by a fresh process. Prints one JSON line with the outcome. Exit codes:
0 = finished (state in the JSON), 2 = ApprovalStale, 3 = other publish error.

Usage: python _worker.py <spec.json>
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path


def main() -> int:
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    from studio.publish import (
        Approval,
        JsonFileStore,
        PublishIntent,
        PublishOperation,
        YouTubeClient,
        errors,
    )

    intent_fields = dict(spec["intent"])
    intent_fields["tags"] = tuple(intent_fields.get("tags") or [])
    intent_fields["playlist_ids"] = tuple(intent_fields.get("playlist_ids") or [])
    if intent_fields.get("publish_at"):
        intent_fields["publish_at"] = datetime.fromisoformat(intent_fields["publish_at"])
    intent = PublishIntent(**intent_fields)
    approval = Approval(
        intent_digest=spec["approval"]["intent_digest"],
        approved_at=datetime.fromisoformat(spec["approval"]["approved_at"]),
    )

    def fake_sleep(seconds: float) -> None:
        # Advance the fake server's virtual clock so processing timelines and
        # backoff behave deterministically without real waits.
        import urllib.request

        request = urllib.request.Request(
            f"{spec['base_url']}/__test/clock/advance",
            data=json.dumps({"seconds": max(seconds, 1.0)}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(request, timeout=10).read()

    client = YouTubeClient(spec["base_url"], lambda: spec["token"])
    store = JsonFileStore(spec["store_dir"])
    operation = PublishOperation(
        operation_id=spec["operation_id"],
        intent=intent,
        approval=approval,
        render_path=spec["render_path"],
        captions_path=spec.get("captions_path"),
        client=client,
        store=store,
        chunk_size=spec.get("chunk_size", 256 * 1024),
        sleep=fake_sleep,
        poll_interval_s=5.0,
        max_polls=spec.get("max_polls", 200),
    )
    try:
        state = operation.run()
    except errors.ApprovalStale as exc:
        print(json.dumps({"outcome": "approval_stale", "error": str(exc)}))
        return 2
    except errors.PublishError as exc:
        print(json.dumps({"outcome": "publish_error", "error": str(exc)}))
        return 3
    finally:
        client.close()
    print(
        json.dumps(
            {
                "outcome": "finished",
                "state": state.state,
                "video_id": state.video_id,
                "error": state.error,
                "privacy_mismatch": state.privacy_mismatch,
                "session_attempts": state.session_attempts,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
