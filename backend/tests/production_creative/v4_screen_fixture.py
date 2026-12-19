"""The round-2 v4 on-screen numbers, sanitized into a fixture.

The round-2 video "One Citation, One Origin" says in its narration that
DeepSeek's tables have "about three hundred and eighty-four million rows",
while cards on screen read "18,165,452 rows", "144,201 rows" and
"10,000,000 rows". The first two numbers are in no script line and no cited
claim; 10,000,000 is the cited Qwen base vocabulary size. The real v4 scene.ts
is not on this machine, so this fixture rebuilds the same evidence from
v4.json (script, claims) and the observed on-screen labels: the scene source
in the shape the renderer compiles, the renderer report in the shape
``screen_number_facts`` reads, and a clean scene for contrast.
"""

from __future__ import annotations

V4_SENTENCES = [
    {
        "line_id": "l1",
        "at_ms": 2000,
        "text": "DeepSeek's next model has two lookup tables, each with about "
        "three hundred and eighty-four million rows.",
    },
    {
        "line_id": "l2",
        "at_ms": 8000,
        "text": "Qwen's smaller model has ten million base vocabulary rows.",
    },
    {
        "line_id": "l15",
        "at_ms": 70000,
        "text": "The ablations show the scalar recovers only a small part of the benefit.",
    },
]

V4_CLAIMS = [
    "DeepSeek-V4.1-Flash-1214's config lists engram_num_embeddings [384006168, 384016682].",
    "Qwen4-35B-A3B's config has ngram_vocab_size_base 10000000 and heads_per_ngram 8.",
    '"engram_num_embeddings": [384006168, 384016682]',
    '"ngram_vocab_size_base": 10000000',
]

#: The v4 scene in the shape the renderer compiles: the fabricated cards the
#: video drew, beside the illustrative values a scene may carry (a hash, a toy
#: row index, a live counter, a computed grid size).
V4_SCENE_TS = """// Sanitized round-2 v4 scene: the cards the video drew beside the tables.
import { defineScene } from "@studio/kit";

const HASH = 0x7F3A;
const COLS = 28;

export default defineScene((k) => {
  const deepseekTable = k.cells({ at: [-2, 0, 0], rows: 6, cols: COLS });
  const deepseekCard = k.card({
    at: [-2, 1.5, 0],
    text: "18,165,452 rows",
    size: 44,
    bg: "accent",
  });
  const qwenCard = k.card({ at: [2, 1.5, 0], text: "144,201 rows", size: 44 });
  const baseCard = k.card({ at: [0, -1.5, 0], text: "10,000,000 rows", size: 44 });
  const hashLabel = k.label({
    at: () => deepseekTable.cellTop(0, 0),
    text: `key 0x${HASH.toString(16)}`,
  });
  const rowLabel = k.label({
    at: () => deepseekTable.cellTop(3, 4),
    text: "row 42",
  });
  const counterLabel = k.label({
    at: () => deepseekTable.cellTop(1, 2),
    text: "17 of 28 cells read",
  });
  const sizeCard = k.card({ at: [0, 0, 2], text: "384M rows", size: 44 });
  k.during(0, null, deepseekCard);
  k.shots([{ at: 0, show: [deepseekTable, deepseekCard] }]);
  return () => {};
});
"""

#: A clean scene: every number on screen is stated by the narration or a
#: cited claim, or is an illustrative value the scene computes.
CLEAN_SCENE_TS = """// A clean scene: the stated number 24, a toy index, a live counter.
import { defineScene } from "@studio/kit";

const ROWS = 24;

export default defineScene((k) => {
  const table = k.cells({ at: [0, 0, 0], rows: ROWS, cols: 4 });
  const card = k.card({ at: [0, 1.5, 0], text: "24 rows", size: 44 });
  const rowLabel = k.label({ at: () => table.cellTop(2, 1), text: "row 3" });
  const counterLabel = k.label({
    at: () => table.cellTop(1, 2),
    text: "17 of 24 cells read",
  });
  k.during(0, null, card);
  k.shots([{ at: 0, show: [table, card] }]);
  return () => {};
});
"""


def _item(kind: str, text: str, alpha: float = 1.0) -> dict:
    return {"kind": kind, "text": text, "alpha": alpha}


#: The renderer report for the v4 scene: the cards above stand while l1 is
#: spoken; the caption is the narration itself and is not a label.
V4_REPORT = {
    "problem_frames": [
        {
            "t_ms": 2000,
            "items": [
                _item("card", "18,165,452 rows"),
                _item("card", "144,201 rows"),
                _item("card", "10,000,000 rows"),
                _item("label", "key 0x7f3a"),
                _item("label", "row 42"),
                _item("label", "17 of 28 cells read"),
                _item("card", "384M rows"),
                _item(
                    "caption",
                    "DeepSeek's next model has two lookup tables, each with "
                    "about three hundred and eighty-four million rows.",
                ),
            ],
        },
    ]
}

CLEAN_REPORT = {
    "problem_frames": [
        {
            "t_ms": 2000,
            "items": [
                _item("card", "24 rows"),
                _item("label", "row 3"),
                _item("label", "17 of 24 cells read"),
            ],
        },
    ]
}
