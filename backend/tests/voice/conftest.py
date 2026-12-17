"""Voice tests need no database.

The shared ``tests/conftest.py`` truncates the capture tables before every
test; migration 0003 (owned by another worker) added tables whose foreign keys
reference ``capture``, which makes that TRUNCATE fail suite-wide. Voice tests
never touch the database, so this directory overrides the cleaning fixture
with a no-op instead of depending on the shared schema.

Also provides the fixtures for the ``live`` tests: endpoint settings (skipped
when unconfigured), an inference client, an output directory under ``out/``
(gitignored), and the ~60 s fixture script with its glossary.
"""

import json
import os
from pathlib import Path

import pytest

from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary
from studio.voice.tts import ScriptSegment

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
MODELS_JSON = Path.home() / ".pi" / "agent" / "models.json"


@pytest.fixture(autouse=True)
def _clean_tables():
    """No-op replacement for the database-cleaning fixture."""
    yield


def _resolve_base_url() -> str | None:
    base_url = os.environ.get("STUDIO_INFERENCE_BASE_URL")
    if base_url:
        return base_url.rstrip("/")
    # Development fallback: read the local models.json (never committed).
    if MODELS_JSON.exists():
        try:
            data = json.loads(MODELS_JSON.read_text())
            provider = data.get("providers", {}).get("collective", {})
            url = provider.get("baseUrl")
            if url:
                return url.rstrip("/")
        except (ValueError, KeyError, AttributeError):
            pass
    return None


@pytest.fixture
def live_base_url() -> str:
    base_url = _resolve_base_url()
    if not base_url:
        pytest.skip("no STUDIO_INFERENCE_BASE_URL (and no local models.json fallback)")
    if not os.environ.get("LLMC_API_KEY"):
        pytest.skip("LLMC_API_KEY not set; cannot call the live endpoint")
    return base_url


@pytest.fixture
def inference_client(live_base_url: str):
    client = InferenceClient(
        live_base_url,
        api_key=os.environ["LLMC_API_KEY"],
        timeout_s=300.0,
        connect_timeout_s=15.0,
        max_retries=2,
    )
    yield client


@pytest.fixture
def out_dir() -> Path:
    path = BACKEND_DIR / "out" / "voice"
    path.mkdir(parents=True, exist_ok=True)
    return path


#: The ~60 s fixture script. Written text is the approved layer; the glossary
#: produces the spoken layer (pronunciation overrides).
FIXTURE_SEGMENTS = [
    ScriptSegment(
        id="s1",
        written=(
            "How do large language models remember so much? "
            "One answer is the PLE weights: a compact table that stores "
            "knowledge the network would otherwise have to compute at runtime."
        ),
    ),
    ScriptSegment(
        id="s2",
        written=(
            "An n-gram model predicts the next word from recent words. "
            "Engram, built for Gemma 3n, extends that idea with per-layer "
            "embeddings that recall patterns at every layer of the network."
        ),
    ),
    ScriptSegment(
        id="s3",
        written=(
            "DeepSeek and Qwen keep a KV cache so attention does not "
            "recompute old tokens. Quantization shrinks the cache: FP8 keeps "
            "most of the quality, and INT4 makes it smaller still."
        ),
    ),
    ScriptSegment(
        id="s4",
        written=(
            "The numbers matter. A checkpoint of 2.5 GB can cover a context "
            "of 262,144 tokens. Softmax still runs over every position, but "
            "the KV cache keeps generation cheap."
        ),
    ),
]

FIXTURE_GLOSSARY_PAIRS = [
    ("PLE", "P L E"),
    ("Gemma 3n", "Gemma three n"),
    ("KV cache", "K V cache"),
    ("FP8", "F P eight"),
    ("INT4", "I N T four"),
    ("2.5 GB", "two point five gigabytes"),
    ("262,144", "two hundred sixty-two thousand, one hundred forty-four"),
]


@pytest.fixture
def fixture_glossary() -> Glossary:
    return Glossary.from_pairs(FIXTURE_GLOSSARY_PAIRS)


@pytest.fixture
def fixture_script() -> tuple[list[ScriptSegment], Glossary, list[str]]:
    """Returns (segments, glossary, expected spoken text per segment)."""
    glossary = Glossary.from_pairs(FIXTURE_GLOSSARY_PAIRS)
    spoken = [glossary.expand(segment.written).spoken_text for segment in FIXTURE_SEGMENTS]
    return FIXTURE_SEGMENTS, glossary, spoken


#: One term-heavy sentence for the voice sweep.
SWEEP_WRITTEN = (
    "The PLE weights, FP8, INT4, the KV cache, softmax, and 2.5 GB of context with 262,144 tokens."
)


@pytest.fixture
def sweep_sentence() -> tuple[str, str]:
    """Returns (written, expected spoken) for the sweep sentence."""
    glossary = Glossary.from_pairs(FIXTURE_GLOSSARY_PAIRS)
    return SWEEP_WRITTEN, glossary.expand(SWEEP_WRITTEN).spoken_text
