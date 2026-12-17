"""Generate readable Markdown reports for director runs under backend/out/director/."""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import text

from studio.director.db import get_sync_engine


def build_project_report(
    database_url: str,
    *,
    project_id: uuid.UUID,
    capture_id: uuid.UUID | None = None,
    elapsed_minutes: float | None = None,
) -> str:
    """Render a readable Markdown report for *project_id* (and optional *capture_id*)."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        proj = (
            conn.execute(
                text("SELECT id, title, goal, state, status_line FROM project WHERE id = :pid"),
                {"pid": project_id},
            )
            .mappings()
            .first()
        )
        transcripts = []
        if capture_id is not None:
            transcripts = (
                conn.execute(
                    text(
                        "SELECT variant, text, model FROM transcript "
                        "WHERE capture_id = :cid ORDER BY created_at ASC"
                    ),
                    {"cid": capture_id},
                )
                .mappings()
                .all()
            )
        messages = (
            conn.execute(
                text(
                    "SELECT role, text, spoken_ms, created_at FROM message "
                    "WHERE project_id = :pid OR (capture_id = :cid AND :cid IS NOT NULL) "
                    "ORDER BY created_at ASC"
                ),
                {"pid": project_id, "cid": capture_id},
            )
            .mappings()
            .all()
        )
        artifacts = (
            conn.execute(
                text(
                    "SELECT id, kind, title, content, created_at FROM artifact "
                    "WHERE project_id = :pid ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        tasks = (
            conn.execute(
                text(
                    "SELECT id, title, goal, capabilities, state, detail, error "
                    "FROM task WHERE project_id = :pid ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        runs = (
            conn.execute(
                text(
                    "SELECT id, kind, state, error FROM run "
                    "WHERE project_id = :pid ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        claims = (
            conn.execute(
                text(
                    """
                    SELECT c.text, c.status, c.quote, c.quote_verified, c.locator,
                           s.title AS source_title, s.url AS source_url
                    FROM claim c
                    LEFT JOIN source s ON s.id = c.source_id
                    WHERE c.project_id = :pid
                    ORDER BY c.created_at ASC
                    """
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )

    lines: list[str] = []
    title = proj["title"] if proj else str(project_id)
    lines.append(f"# Director Report: {title}")
    lines.append("")
    if proj:
        lines.append(f"- **Goal**: {proj['goal']}")
        lines.append(f"- **State**: {proj['state']} ({proj['status_line']})")
    if elapsed_minutes is not None:
        lines.append(f"- **Elapsed minutes**: {elapsed_minutes:.2f}")
    lines.append("")

    if transcripts:
        lines.append("## Transcripts")
        for tr in transcripts:
            lines.append(f"### {tr['variant']} ({tr['model'] or 'model'})")
            lines.append(tr["text"])
            lines.append("")

    triage_art = next((a for a in artifacts if a["kind"] == "triage"), None)
    if triage_art and isinstance(triage_art["content"], dict):
        lines.append("## Triage Items")
        for item in triage_art["content"].get("items", []):
            lines.append(
                f"- **{item.get('kind')}** — {item.get('title') or item.get('short') or ''}: "
                f'quote="{item.get("quote", "")}"'
            )
        lines.append("")

    lines.append("## Conversation")
    for m in messages:
        spoken = f" ({m['spoken_ms']} ms)" if m["spoken_ms"] else ""
        lines.append(f"- **{m['role']}{spoken}**: {m['text']}")
    lines.append("")

    plan_arts = [a for a in artifacts if a["kind"] == "research_plan"]
    lines.append("## Research Plan & Tasks")
    for pa in plan_arts:
        content = dict(pa["content"] or {})
        lines.append(f"### {pa['title']}")
        for pt in content.get("tasks", []):
            lines.append(
                f"- **{pt.get('title')}** (model: `{pt.get('model')}`, "
                f"caps: {pt.get('capabilities')}): {pt.get('goal')}"
            )
    if tasks:
        lines.append("### Executed Tasks")
        for t in tasks:
            lines.append(
                f"- **{t['title']}** [{t['state']}] caps={t['capabilities']} — {t['detail']}"
                + (f" (error: {t['error']})" if t["error"] else "")
            )
    lines.append("")

    calc_by_id = {
        str(a["id"]): dict(a["content"] or {})
        for a in artifacts
        if a["kind"] == "calculation" and isinstance(a["content"], dict)
    }
    lines.append(f"## Claims ({len(claims)})")
    for idx, c in enumerate(claims, start=1):
        src_info = f" — [{c['source_title']}]({c['source_url']})" if c["source_url"] else ""
        lines.append(f"- **[{c['status']}]** C{idx}: {c['text']}{src_info}")
        if c["quote"]:
            lines.append(
                f"  - Quote (verified={c['quote_verified']}, {c['locator']}): `{c['quote']}`"
            )
        if c["locator"] and str(c["locator"]).startswith("calculation:"):
            cid = str(c["locator"]).removeprefix("calculation:").strip()
            calc = calc_by_id.get(cid)
            if calc:
                lines.append(
                    f"  - Calculation: `{calc.get('expression')} = {calc.get('result')} "
                    f"{calc.get('unit') or ''}` (inputs={calc.get('inputs')}, "
                    f"uses={calc.get('derived_from')})"
                )
    lines.append("")

    mo_art = next((a for a in reversed(artifacts) if a["kind"] == "mental_object"), None)
    if mo_art and isinstance(mo_art["content"], dict):
        mo = mo_art["content"]
        lines.append("## Mental Object")
        lines.append(f"- **Summary**: {mo.get('summary', '')}")
        lines.append(f"- **Mechanism**: {mo.get('mechanism', '')}")
        lines.append(f"- **Picture**: {mo.get('picture', '')}")
        lines.append("- **Maps to**: " + "; ".join(mo.get("maps_to") or []))
        lines.append("- **Breaks at**: " + "; ".join(mo.get("breaks_at") or []))
        lines.append("- **Viewer can predict**: " + "; ".join(mo.get("viewer_can_predict") or []))
        lines.append("")

    tr_art = next((a for a in reversed(artifacts) if a["kind"] == "treatments"), None)
    if tr_art and isinstance(tr_art["content"], dict):
        lines.append("## 4 Treatments")
        for idx, tr in enumerate(tr_art["content"].get("treatments", []), start=1):
            lines.append(f"### {idx}. {tr.get('title', '')}")
            lines.append(f"- **Mental model**: {tr.get('mental_model', '')}")
            lines.append(f"- **Spatial representation**: {tr.get('spatial_representation', '')}")
            lines.append(f"- **What moves and why**: {tr.get('what_moves_and_why', '')}")
            lines.append(f"- **Where it breaks**: {tr.get('where_it_breaks', '')}")
            lines.append(f"- **Viewer can predict**: {tr.get('viewer_can_predict', '')}")
            lines.append("")

    metric_arts = [a for a in artifacts if a["kind"] == "run_metrics"]
    if metric_arts:
        lines.append("## Token & Timing Metrics")
        total_in = 0
        total_out = 0
        total_step_s = 0.0
        for ma in metric_arts:
            c = dict(ma["content"] or {})
            total_in += int(c.get("total_input_tokens", 0))
            total_out += int(c.get("total_output_tokens", 0))
            steps = list(c.get("steps", []))
            run_step_s = sum(float(s.get("elapsed_s") or 0.0) for s in steps)
            total_step_s += run_step_s
            lines.append(
                f"- Run elapsed (wall): {c.get('elapsed_minutes', 0):.2f} min | "
                f"step sum: {run_step_s:.1f}s ({run_step_s / 60.0:.2f} min) | "
                f"in={c.get('total_input_tokens', 0)} out={c.get('total_output_tokens', 0)}"
            )
            lines.append("")
            lines.append("| Step | Model | Requests | Input Tokens | Output Tokens | Elapsed (s) |")
            lines.append("|---|---|---:|---:|---:|---:|")
            for step in steps:
                step_name = str(step.get("step") or "").replace("|", "\\|")
                elapsed = (
                    f"{float(step['elapsed_s']):.1f}" if step.get("elapsed_s") is not None else "-"
                )
                lines.append(
                    f"| `{step_name}` | `{step.get('model')}` | "
                    f"{step.get('requests', 0)} | {step.get('input_tokens', 0)} | "
                    f"{step.get('output_tokens', 0)} | {elapsed} |"
                )
            lines.append("")
        lines.append(
            f"- **Total tokens**: input={total_in}, output={total_out}, sum={total_in + total_out} "
            f"(sum of step times={total_step_s:.1f}s)"
        )

    scm_arts = [a for a in artifacts if a["kind"] == "statement_claim_map"]
    if scm_arts:
        latest_scm = dict(scm_arts[-1]["content"] or {})
        stmts = list(latest_scm.get("statements") or [])
        lines.append("")
        lines.append("## Statement-to-Claim Table")
        lines.append("| Section | Statement | Claim IDs | Status | Notes |")
        lines.append("|---|---|---|---|---|")
        for st in stmts:
            sec = str(st.get("section") or "")
            if st.get("field"):
                sec = f"{sec}.{st['field']}"
            txt = str(st.get("statement") or "").replace("|", "\\|").replace("\n", " ")
            cids = ", ".join(st.get("claim_ids") or []) or "-"
            if st.get("removed"):
                status = "removed"
            elif not st.get("is_factual", True):
                status = "non-factual"
            elif st.get("is_explicit_assumption"):
                status = "assumption"
            elif st.get("ok"):
                status = "backed"
            else:
                status = "unbacked"
            note_txt = str(st.get("reason") or "").replace("|", "\\|").replace("\n", " ")
            lines.append(f"| `{sec}` | {txt} | {cids} | {status} | {note_txt} |")
        if latest_scm.get("removed_statements"):
            lines.append(f"- Removed unbacked statements: {latest_scm['removed_statements']}")
        if latest_scm.get("ranking_stats"):
            rs = latest_scm["ranking_stats"]
            lines.append(
                f"- Claim mix: direct={rs.get('direct_count', 0)}, "
                f"background={rs.get('background_count', 0)}, total={rs.get('total', 0)}"
            )

    review_arts = [a for a in artifacts if a["kind"] == "grounding_review"]
    if review_arts:
        lines.append("")
        lines.append("## Reviewer Grounding Flags")
        for ra in review_arts:
            rc = dict(ra["content"] or {})
            lines.append(
                f"- Remaining suspicious items after repair: "
                f"claim_names={rc.get('claim_names')}, numbers={rc.get('numbers')}, "
                f"proper_names={rc.get('proper_names')}, indexing={rc.get('indexing')}, "
                f"model_mismatches={rc.get('model_mismatches')}"
            )

    failure_arts = [a for a in artifacts if a["kind"] == "model_failure"]
    run_errors = [r for r in runs if r["error"]]
    if failure_arts or run_errors:
        lines.append("")
        lines.append("## Model Failures & Timeouts")
        for fa in failure_arts:
            fc = dict(fa["content"] or {})
            lines.append(
                f"- `{fc.get('step')}` ({fc.get('model')}) "
                f"{'timed out' if fc.get('timed_out') else 'failed'} "
                f"in {fc.get('elapsed_s', 0):.2f}s — {fc.get('error_type')}: {fc.get('error')}"
            )
        for re_row in run_errors:
            lines.append(f"- Run `{str(re_row['id'])[:8]}` [{re_row['state']}]: {re_row['error']}")

    return "\n".join(lines) + "\n"


def write_project_report(
    out_path: Path,
    database_url: str,
    *,
    project_id: uuid.UUID,
    capture_id: uuid.UUID | None = None,
    elapsed_minutes: float | None = None,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text_body = build_project_report(
        database_url,
        project_id=project_id,
        capture_id=capture_id,
        elapsed_minutes=elapsed_minutes,
    )
    out_path.write_text(text_body, encoding="utf-8")
    return out_path
