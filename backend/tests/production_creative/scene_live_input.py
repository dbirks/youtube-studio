"""Parsed newest director report + claim ledger for the scene-quality live round.

Snapshot of the live-input parsing used by the script-quality worker, kept local so
scene live runs do not depend on concurrently edited scripting modules.
"""

from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent.parent
REPORT_DIR = BACKEND / "out" / "director"

#: Second claims file, marked as factcheck in the ledger. Curated verbatim in
#: substance from docs/research/2026-12-16-topic-ngram-ple-factcheck.md.
FACTCHECK_CLAIMS = [
    "Qwen4-35B-A3B is a 35B model with 3B activated, plus a 20B n-gram "
    "embedding table injected at layer 2.",
    "Qwen3.8-Flash-Next carries a 51B n-gram embedding table, also injected at layer 2.",
    "Qwen hashes raw token ids of bigram and trigram contexts into prime-sized "
    "buckets, 8 heads per order, from one concatenated embedding table.",
    "Qwen gates the retrieved n-gram vector against the current hidden state "
    "and adds it before attention at layer 2 only.",
    "Qwen places the table at layer 2 so host-memory prefetch overlaps the "
    "first layer's compute; one layer is sufficient.",
    "Qwen's embedding table can be offloaded to host memory and overlapped "
    "with model computation through asynchronous prefetching.",
    "DeepSeek-V4.1-Flash ships 196B Engram parameters at layers 1 and 14, "
    "with n-gram orders 2, 3, 4 and 8 hash heads per order.",
    "DeepSeek stores the Engram tables in FP8 and prefetches rows from host "
    "memory with background RDMA transfers.",
    "A gate compares the retrieved memory with the current context; when the "
    "row contradicts the context, the gate suppresses it.",
    "Engram relieves the backbone's early layers from static reconstruction "
    "and frees attention capacity for global context.",
    "Table rows are static context-independent priors; hash collisions make "
    "unrelated phrases share rows, and the gate can suppress a row but not edit it.",
    "Under a fixed parameter budget, Qwen's own test shows lower loss with "
    "the table but no clear improvement over the MoE-only baseline on "
    "downstream benchmarks.",
    "DeepSeek's two Engram tables hold about 768 million rows; at 264 bytes "
    "per row that is about 203 GB in host memory.",
    "Vocabulary scaling lowers training loss monotonically while downstream "
    "performance does not follow the same trend.",
    "The Engram paper injects at layers 2 and 15; DeepSeek-V4.1-Flash uses "
    "zero-indexed layers 1 and 14; Qwen uses layer 2.",
    "Counted from 1, DeepSeek-V4.1-Flash's two lookup modules sit at layers 2 "
    "and 15 and Qwen's table sits at layer 2; DeepSeek's zero-indexed ids are "
    "1 and 14, and scripts speak the counted-from-1 numbers only.",
]


def _latest_report() -> Path:
    reports = sorted(REPORT_DIR.glob("live-report-*.md"))
    if not reports:
        raise FileNotFoundError("no director live report found")
    return reports[-1]


def _section(text: str, start: str, end: str) -> str:
    begin = text.find(start)
    if begin == -1:
        return ""
    finish = text.find(end, begin + len(start))
    return text[begin + len(start) : finish if finish != -1 else len(text)]


def _parse_report(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    begin = raw.find("# Director Report:")
    next_report = raw.find("\n# Director Report:", begin + 1)
    first = raw[begin : next_report if next_report != -1 else len(raw)]

    mo_block = _section(first, "## Mental Object", "## 4 Treatments")
    mental: dict = {}
    for line in mo_block.splitlines():
        match = re.match(r"- \*\*(\w[\w ]*)\*\*: (.+)", line.strip())
        if match:
            key = match.group(1).strip().lower().replace(" ", "_")
            mental[key] = match.group(2).strip()

    treatments: list[dict] = []
    tr_block = _section(first, "## 4 Treatments", "## Token & Timing Metrics")
    titles = list(re.finditer(r"^### (\d+)\. (.+)$", tr_block, re.M))
    fields = {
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
                treatment[fields[line_match.group(1)]] = line_match.group(2).strip()
        if len(treatment) == 6:
            treatments.append(treatment)

    claims: list[tuple[str, str]] = []
    for line in _section(first, "## Claims", "## Mental Object").splitlines():
        match = re.match(r"- \*\*\[(\w+)\]\*\* (.+?)(?: — \[|$)", line.strip())
        if match:
            claims.append((match.group(2).strip(), match.group(1)))
    return {"mental_object": mental, "treatments": treatments[:4], "claims": claims}


def _ledger(parsed: dict) -> dict[str, dict]:
    ledger: dict[str, dict] = {}
    for index, (body, status) in enumerate(parsed["claims"]):
        claim_id = f"report-{index + 1}"
        ledger[claim_id] = {
            "id": claim_id,
            "text": body,
            "status": status
            if status in ("sourced", "assumed", "disputed", "measured")
            else "assumed",
            "source": "newest director live report",
        }
    for index, body in enumerate(FACTCHECK_CLAIMS):
        claim_id = f"factcheck-{index + 1}"
        ledger[claim_id] = {
            "id": claim_id,
            "text": body,
            "status": "sourced",
            "source": "docs/research/2026-12-16-topic-ngram-ple-factcheck.md (second claims file)",
        }
    return ledger
