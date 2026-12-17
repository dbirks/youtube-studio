"""Seed a live creative project from the real director report plus the verified
fact-check numbers, and resolve stored frame/video artifact paths."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import text

from studio.core.media import resolve_artifact_path
from studio.director.db import get_sync_engine, utcnow

BACKEND = Path(__file__).resolve().parent.parent.parent
REPORT_PATH = BACKEND / "out" / "director" / "live-report-20261217-054033.md"

#: Additional verified facts from docs/research/2026-12-16-topic-ngram-ple-factcheck.md
#: (A7, V3/V4/V7, Q12/Q17/Q? exact arithmetic); curated so the script can use
#: readable numbers that occur verbatim in a cited claim.
FACTCHECK_CLAIMS = [
    (
        "Each Engram row is 264 bytes: 256 FP8 values plus 8 scale bytes.",
        "measured",
    ),
    (
        "DeepSeek places Engram memory at layers 1 and 14 and reads 24 rows of 264 bytes, "
        "about 203 GB in total; 3 orders and 8 heads make 24 shards.",
        "measured",
    ),
    (
        "Qwen routes its n-gram table to layer 2 and can offload it to host memory "
        "with asynchronous prefetching.",
        "sourced",
    ),
    (
        "An offloaded Engram layer paid a peak penalty of only 2.8%.",
        "sourced",
    ),
    (
        "Hashing an n-gram order and head selects a shard row; changing layer IDs moves "
        "the shelves without changing the lookup cost.",
        "assumed",
    ),
]


def _parse_section(text: str, start: str, end: str) -> str:
    begin = text.find(start)
    if begin == -1:
        return ""
    finish = text.find(end, begin + len(start))
    return text[begin + len(start) : finish if finish != -1 else len(text)]


def parse_report_inputs(path: Path = REPORT_PATH) -> dict:
    raw = path.read_text(encoding="utf-8")
    begin = raw.find("# Director Report:")
    if begin == -1:
        begin = 0
    next_report = raw.find("\n# Director Report:", begin + 1)
    first = raw[begin : next_report if next_report != -1 else len(raw)]
    mo_block = _parse_section(first, "## Mental Object", "## 4 Treatments")
    mental: dict = {}
    labels = {
        "Summary": "summary",
        "Mechanism": "mechanism",
        "Picture": "picture",
        "Maps to": "maps_to",
        "Breaks at": "breaks_at",
        "Viewer can predict": "viewer_can_predict",
    }
    for line in mo_block.splitlines():
        match = re.match(r"- \*\*(.+?)\*\*: (.+)", line.strip())
        if not match:
            continue
        key = labels.get(match.group(1))
        if not key:
            continue
        value = match.group(2).strip()
        if key in ("maps_to", "breaks_at", "viewer_can_predict"):
            parts = [part.strip().strip(".") for part in value.split(";") if part.strip()]
            mental[key] = parts
        else:
            mental[key] = value
    tr_block = _parse_section(first, "## 4 Treatments", "## Token & Timing")
    titles = list(re.finditer(r"^### (\d+)\. (.+)$", tr_block, flags=re.M))
    treatments: list[dict] = []
    field_map = {
        "Mental model": "mental_model",
        "Spatial representation": "spatial_representation",
        "What moves and why": "what_moves_and_why",
        "Where it breaks": "where_it_breaks",
        "Viewer can predict": "viewer_can_predict",
    }
    for index, match in enumerate(titles):
        end = titles[index + 1].start() if index + 1 < len(titles) else len(tr_block)
        block = tr_block[match.end() : end]
        treatment = {"title": match.group(2).strip()}
        for line in block.splitlines():
            line_match = re.match(
                r"- \*\*(Mental model|Spatial representation|What moves and why|"
                r"Where it breaks|Viewer can predict)\*\*: (.+)",
                line.strip(),
            )
            if line_match:
                treatment[field_map[line_match.group(1)]] = line_match.group(2).strip()
        if len(treatment) == 6:
            treatments.append(treatment)
    claim_lines = _parse_section(first, "## Claims", "## Mental Object")
    report_claims: list[tuple[str, str]] = []
    for line in claim_lines.splitlines():
        match = re.match(r"- \*\*\[(\w+)\]\*\* (.+?)(?: — \[|$)", line.strip())
        if match:
            report_claims.append((match.group(2).strip(), match.group(1)))
    claims = report_claims + FACTCHECK_CLAIMS
    return {"mental_object": mental, "treatments": treatments[:4], "claims": claims}


def seed_live_project(database_url: str, round_dir: Path) -> dict:
    parsed = parse_report_inputs()
    eng = get_sync_engine(database_url)
    # Ignore work left by an interrupted earlier live run: one live run dispatches
    # exactly its own job, even if an old process left pending outbox rows behind.
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE job_outbox SET state = 'failed' WHERE state IN "
                "('pending', 'dispatched') AND job_type IN "
                "('start_produce', 'start_revise', 'retry_revision')"
            )
        )
        conn.execute(
            text(
                "UPDATE run SET state = 'failed', error = 'Stopped when a new live run started' "
                "WHERE state IN ('queued', 'running')"
            )
        )
    with eng.connect() as conn:
        existing = (
            conn.execute(
                text(
                    """
                    SELECT r.id AS revision_id, r.candidate_id, r.project_id, p.id AS pid
                    FROM project p
                    JOIN candidate c ON c.project_id = p.id
                    JOIN revision r ON r.candidate_id = c.id
                    WHERE p.title = 'N-gram and per-layer embeddings explainer'
                      AND r.state = 'ready'
                      AND EXISTS (
                          SELECT 1 FROM artifact a
                          WHERE a.revision_id = r.id AND a.kind = 'creative_manifest'
                      )
                    ORDER BY r.number ASC
                    LIMIT 1
                    """
                )
            )
            .mappings()
            .first()
        )
        if existing is not None:
            claim_ids = (
                conn.execute(
                    text("SELECT id FROM claim WHERE project_id = :pid ORDER BY created_at ASC"),
                    {"pid": existing["project_id"]},
                )
                .scalars()
                .all()
            )
            round_dir.mkdir(parents=True, exist_ok=True)
            return {
                "project_id": str(existing["project_id"]),
                "candidate_id": str(existing["candidate_id"]),
                "revision_id": str(existing["revision_id"]),
                "claim_ids": [str(cid) for cid in claim_ids],
                "parsed": parsed,
                "reused": True,
            }
    project_id = uuid.uuid4()
    candidate_id = uuid.uuid4()
    revision_id = uuid.uuid4()
    now = utcnow()
    claim_ids: list[str] = []
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, :title, :goal, 'producing', "
                "'Producing live candidate', :now, :now)"
            ),
            {
                "id": project_id,
                "slug": f"live-creative-{project_id.hex[:8]}",
                "title": "N-gram and per-layer embeddings explainer",
                "goal": "Explain per-layer embeddings and n-gram lookup tables, "
                "and compare DeepSeek and Qwen.",
                "now": now,
            },
        )
        treatment0 = parsed["treatments"][0]
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position, created_at, "
                "updated_at) VALUES (:id, :pid, :title, :idea, 0, :now, :now)"
            ),
            {
                "id": candidate_id,
                "pid": project_id,
                "title": treatment0["title"],
                "idea": (
                    f"Mental model: {treatment0['mental_model']}\n"
                    f"Spatial representation: {treatment0['spatial_representation']}"
                ),
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, kind, title, mime_type, content, "
                "search_text, created_at) VALUES (:id, :pid, 'mental_object', 'Mental object', "
                "'application/json', CAST(:content AS jsonb), 'mental object', :now)"
            ),
            {
                "id": uuid.uuid4(),
                "pid": project_id,
                "content": json.dumps(parsed["mental_object"]),
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, kind, title, mime_type, content, "
                "search_text, created_at) VALUES (:id, :pid, 'treatments', 'Four treatments', "
                "'application/json', CAST(:content AS jsonb), 'treatments', :now)"
            ),
            {
                "id": uuid.uuid4(),
                "pid": project_id,
                "content": json.dumps({"treatments": parsed["treatments"]}),
                "now": now,
            },
        )
        for body, status in parsed["claims"]:
            cid = uuid.uuid4()
            claim_ids.append(str(cid))
            conn.execute(
                text(
                    "INSERT INTO claim (id, project_id, text, status, created_at) "
                    "VALUES (:id, :pid, :body, :status, :now)"
                ),
                {
                    "id": cid,
                    "pid": project_id,
                    "body": body,
                    "status": status[:8] if status != "measured" else "measured",
                    "now": now,
                },
            )
        conn.execute(
            text(
                """
                INSERT INTO revision (
                    id, candidate_id, project_id, number, parent_ids, branch, state,
                    progress, detail, mental_object, voice, created_at, updated_at
                )
                VALUES (
                    :id, :cid, :pid, 1, '[]'::jsonb, false, 'queued', 0.0, 'Queued',
                    CAST(:mo AS jsonb), '{"model": "kokoro-82m", "voice": "af_heart"}'::jsonb,
                    :now, :now
                )
                """
            ),
            {
                "id": revision_id,
                "cid": candidate_id,
                "pid": project_id,
                "mo": json.dumps(parsed["mental_object"]),
                "now": now,
            },
        )
    round_dir.mkdir(parents=True, exist_ok=True)
    return {
        "project_id": str(project_id),
        "candidate_id": str(candidate_id),
        "revision_id": str(revision_id),
        "claim_ids": claim_ids,
        "parsed": parsed,
        "reused": False,
    }


def spawn_live_worker(
    *,
    database_url: str,
    media_dir: Path,
    work_dir: Path,
    spool: Path,
    dbos_schema: str,
    executor_id: str,
    log_path: Path,
    base_url: str,
    api_key: str,
) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(
        {
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(media_dir),
            "STUDIO_DBOS_SCHEMA": dbos_schema,
            "STUDIO_EXECUTOR_ID": executor_id,
            "STUDIO_RENDERER_SPOOL": str(spool),
            "STUDIO_CREATIVE_WORK_DIR": str(work_dir),
            "STUDIO_CREATIVE_RENDER_POLL_S": "2.0",
            "STUDIO_CREATIVE_PREVIEW_DEADLINE_S": "600",
            "STUDIO_CREATIVE_FINAL_DEADLINE_S": "1800",
            "STUDIO_INFERENCE_BASE_URL": base_url,
            "LLMC_API_KEY": api_key,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    env.pop("STUDIO_CREATIVE_TEST_SETUP", None)
    env.pop("STUDIO_CREATIVE_SCENARIO", None)
    fh = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve().parent / "worker_script.py")],
        cwd=BACKEND,
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    proc._live_log_fh = fh  # type: ignore[attr-defined]
    proc._live_log_path = log_path  # type: ignore[attr-defined]
    return proc


def spawn_live_renderer(spool: Path, log_path: Path) -> subprocess.Popen:
    renderer_dir = BACKEND.parent / "renderer"
    fh = open(log_path, "wb")
    proc = subprocess.Popen(
        ["node", "build/cli.js", "--watch", "--spool", str(spool)],
        cwd=renderer_dir,
        stdin=subprocess.DEVNULL,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    proc._live_log_fh = fh  # type: ignore[attr-defined]
    return proc


def stop_live_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    fh = getattr(proc, "_live_log_fh", None)
    if fh is not None:
        fh.close()


def revision_frames(
    database_url: str, revision_id: str, media_dir: Path
) -> tuple[list[Path], list[Path]]:
    """Return (stored frame artifact paths, stored video path) for a revision."""
    eng = get_sync_engine(database_url)
    revision_uuid = uuid.UUID(revision_id)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT title, path FROM artifact WHERE revision_id = :rid "
                    "AND kind = 'frame' ORDER BY title ASC"
                ),
                {"rid": revision_uuid},
            )
            .mappings()
            .all()
        )
        video = conn.execute(
            text(
                "SELECT a.path FROM artifact a JOIN revision r ON r.video_artifact_id = a.id "
                "WHERE r.id = :rid"
            ),
            {"rid": revision_uuid},
        ).scalar_one_or_none()
    frames = []
    for row in rows:
        try:
            frames.append(resolve_artifact_path(media_dir, row["path"]))
        except Exception:
            continue
    videos = [resolve_artifact_path(media_dir, video)] if video else []
    return frames, videos
