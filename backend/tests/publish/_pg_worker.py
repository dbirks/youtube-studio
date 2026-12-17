"""Child-process worker for the Postgres store tests.

Same contract as ``_worker.py`` (one JSON line outcome, exit 0 finished /
3 publish error), but the operation state lives in Postgres via
:class:`studio.publish.pg_store.PostgresOperationStore`.

Usage: python _pg_worker.py <spec.json>

Spec keys: base_url, token, operation_id, dsn, project_id, revision_id,
render_path, captions_path, chunk_size, lease_ttl_s, intent{...},
approval{intent_digest, approved_at}.
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime
from pathlib import Path


def main() -> int:
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    from studio.publish import (
        Approval,
        PublishIntent,
        PublishOperation,
        YouTubeClient,
        errors,
    )
    from studio.publish.pg_store import PostgresOperationStore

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
    store = PostgresOperationStore(
        spec["dsn"],
        project_id=uuid.UUID(spec["project_id"]),
        revision_id=uuid.UUID(spec["revision_id"]),
    )
    operation = PublishOperation(
        operation_id=spec["operation_id"],
        intent=intent,
        approval=approval,
        render_path=spec["render_path"],
        captions_path=spec.get("captions_path"),
        client=client,
        store=store,
        chunk_size=spec.get("chunk_size", 256 * 1024),
        lease_ttl_s=spec.get("lease_ttl_s", 30.0),
        sleep=fake_sleep,
        poll_interval_s=5.0,
        max_polls=spec.get("max_polls", 200),
    )
    try:
        state = operation.run()
    except errors.PublishError as exc:
        print(
            json.dumps({"outcome": "publish_error", "type": type(exc).__name__, "error": str(exc)})
        )
        return 3
    finally:
        client.close()
        store.close()
    print(
        json.dumps(
            {
                "outcome": "finished",
                "state": state.state,
                "video_id": state.video_id,
                "error": state.error,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
