"""Central model-call resilience: reasoning starvation, busy backends, advisory grading.

Seen live in the Docker app (round-2 research, real model, 2026-12-20): mo_grader
died with ``OutputTokenLimitExceeded`` at its 6144 budget (reasoning alone exhausted
it) and the whole research run failed; explain_pick/explain_divide starved on both
retries; a 429 "backend at capacity" failed the task after two ~5 s retries. These
tests pin the central defences offline: starvation retries with doubled budget
(x2, x4, capped), capacity errors wait on an exponential ladder honouring
Retry-After, a stop during a wait ends promptly, and an advisory grader that still
fails warns and continues instead of failing the run.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelRateLimitError, OutputTokenLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage

from studio.director import agents as agents_mod
from studio.director.agents import run_agent_timed
from studio.director.agents_explore import run_mental_object_grader
from studio.director.config import (
    CAPACITY_BACKOFF_DELAYS_S,
    MAX_STARVED_RETRY_BUDGET,
    REASONING_TOKEN_FLOOR,
    RuntimeModels,
    build_model_settings,
    is_capacity_error,
    is_connection_blip,
    retry_after_seconds,
    run_with_model_resilience,
    set_model_override,
)
from studio.director.schemas import (
    ClaimProposal,
    EngineerComprehension,
    MentalObjectSpec,
)


def _starved(budget: object) -> OutputTokenLimitExceeded:
    return OutputTokenLimitExceeded(
        f"Model token limit ({budget}) exceeded before any response was generated."
    )


def _busy() -> ModelRateLimitError:
    return ModelRateLimitError(
        model_name="m",
        message="status_code: 429, model_name: m, body: {'error': 'backend at capacity'}",
        body=None,
    )


def _runtime_models() -> RuntimeModels:
    return RuntimeModels(
        director_model="m",
        image_model="m",
        task_model="m",
        asr_model="m",
        asr_word_model="m",
        base_url=None,
        api_key=None,
    )


def _function_model(respond) -> FunctionModel:
    return FunctionModel(respond)  # type: ignore[arg-type]


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record every backoff wait instead of sleeping through it."""
    recorded: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return recorded


# ---------------------------------------------------------------------------
# The driver: reasoning starvation


async def test_a_starved_answer_is_retried_at_double_the_budget():
    budgets: list[int | None] = []

    async def factory(budget: int | None) -> str:
        budgets.append(budget)
        if len(budgets) == 1:
            raise _starved(budget)
        return "ok"

    assert await run_with_model_resilience(factory, budget=1000, step="s") == "ok"
    assert budgets == [1000, 2000]


async def test_two_starvations_then_success_at_quadruple_the_budget():
    budgets: list[int | None] = []

    async def factory(budget: int | None) -> str:
        budgets.append(budget)
        if len(budgets) <= 2:
            raise _starved(budget)
        return "ok"

    assert await run_with_model_resilience(factory, budget=1000, step="s") == "ok"
    assert budgets == [1000, 2000, 4000]


async def test_starvation_retries_stop_at_the_cap():
    budgets: list[int | None] = []

    async def factory(budget: int | None) -> str:
        budgets.append(budget)
        raise _starved(budget)

    # 24576 -> 32768 (cap); a third doubling would not raise the budget, so the
    # starvation at the cap is a real limit and ends the step.
    with pytest.raises(OutputTokenLimitExceeded):
        await run_with_model_resilience(factory, budget=24576, step="s")
    assert budgets == [24576, MAX_STARVED_RETRY_BUDGET]

    budgets.clear()
    with pytest.raises(OutputTokenLimitExceeded):
        await run_with_model_resilience(factory, budget=MAX_STARVED_RETRY_BUDGET, step="s")
    assert budgets == [MAX_STARVED_RETRY_BUDGET]


async def test_an_unknown_budget_retries_at_the_reasoning_floor():
    budgets: list[int | None] = []

    async def factory(budget: int | None) -> str:
        budgets.append(budget)
        if len(budgets) == 1:
            raise _starved(None)
        return "ok"

    assert await run_with_model_resilience(factory, budget=None, step="s") == "ok"
    assert budgets == [None, REASONING_TOKEN_FLOOR]


async def test_starvation_retries_log_one_warning_per_retry(caplog: pytest.LogCaptureFixture):
    async def factory(budget: int | None) -> str:
        if budget is None or budget < 2000:
            raise _starved(budget)
        return "ok"

    with caplog.at_level(logging.WARNING, logger="studio.test.resilience"):
        log = logging.getLogger("studio.test.resilience")
        await run_with_model_resilience(factory, budget=1000, step="mo_grader", logger=log)
    starvation_logs = [r for r in caplog.records if "Reasoning starved mo_grader" in r.getMessage()]
    assert len(starvation_logs) == 1
    assert "2000" in starvation_logs[0].getMessage()


# ---------------------------------------------------------------------------
# The driver: busy backend (429 / 503 / "backend at capacity")


async def test_capacity_errors_wait_on_the_ladder_then_succeed(waits: list[float]):
    attempts = {"n": 0}

    async def factory(budget: int | None) -> str:
        attempts["n"] += 1
        if attempts["n"] <= 3:
            raise _busy()
        return "ok"

    assert await run_with_model_resilience(factory, budget=1000, step="s") == "ok"
    assert attempts["n"] == 4
    assert len(waits) == 3
    for wait, base in zip(waits, CAPACITY_BACKOFF_DELAYS_S[:3], strict=True):
        assert base <= wait <= base + 2.0  # the ladder rung plus jitter


async def test_capacity_gives_up_after_the_full_ladder(waits: list[float]):
    attempts = {"n": 0}

    async def factory(budget: int | None) -> str:
        attempts["n"] += 1
        raise _busy()

    with pytest.raises(ModelRateLimitError):
        await run_with_model_resilience(factory, budget=1000, step="s")
    assert attempts["n"] == 1 + len(CAPACITY_BACKOFF_DELAYS_S)
    assert len(waits) == len(CAPACITY_BACKOFF_DELAYS_S)
    # The whole ladder waits under ~6 minutes so a stop is felt promptly.
    assert sum(waits) < 360.0


async def test_retry_after_is_honoured(waits: list[float]):
    attempts = {"n": 0}

    async def factory(budget: int | None) -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            error = _busy()
            error.retry_after = 45.0
            raise error
        return "ok"

    assert await run_with_model_resilience(factory, budget=1000, step="s") == "ok"
    assert waits == [45.0]


async def test_a_short_retry_after_never_shortens_the_ladder(waits: list[float]):
    """Seen live: the endpoint sends Retry-After: 1 with "backend at capacity", which
    turned the ladder into five one-second retries and failed the script check."""
    attempts = {"n": 0}

    async def factory(budget: int | None) -> str:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            error = _busy()
            error.retry_after = 1.0
            raise error
        return "ok"

    assert await run_with_model_resilience(factory, budget=1000, step="s") == "ok"
    assert len(waits) == 2
    assert waits[0] >= CAPACITY_BACKOFF_DELAYS_S[0]
    assert waits[1] >= CAPACITY_BACKOFF_DELAYS_S[1]


async def test_capacity_detection_covers_the_endpoint_wording():
    assert is_capacity_error(_busy())
    assert is_capacity_error(
        RuntimeError("ModelRateLimitError: status_code: 429 'backend at capacity'")
    )
    assert not is_capacity_error(RuntimeError("bad request: unknown field"))
    assert not is_capacity_error(_starved(1000))
    # Connection blips are a separate, shorter defence.
    assert is_connection_blip(httpx.ConnectError("connection refused"))
    assert not is_connection_blip(_busy())


async def test_retry_after_reads_headers_and_the_parsed_field():
    error = ModelRateLimitError(model_name="m", message="x", body=None)
    error.headers = {"retry-after": "30"}
    assert retry_after_seconds(error) == 30.0
    error2 = _busy()
    error2.retry_after = 12.5
    assert retry_after_seconds(error2) == 12.5
    assert retry_after_seconds(RuntimeError("no hint")) is None


async def test_a_stop_during_backoff_ends_promptly(monkeypatch: pytest.MonkeyPatch):
    real_sleep = asyncio.sleep
    reached = asyncio.Event()

    async def fake_sleep(delay: float) -> None:
        reached.set()
        await real_sleep(3600)  # would hang forever without the cancel

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    async def factory(budget: int | None) -> str:
        raise _busy()

    task = asyncio.create_task(run_with_model_resilience(factory, budget=1000, step="s"))
    await asyncio.wait_for(reached.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_connection_blips_get_a_short_ladder(waits: list[float]):
    attempts = {"n": 0}

    async def factory(budget: int | None) -> str:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise httpx.ConnectError("connection refused")
        return "ok"

    assert await run_with_model_resilience(factory, budget=1000, step="s") == "ok"
    assert len(waits) == 2


# ---------------------------------------------------------------------------
# run_agent_timed: the one place every director call goes through


async def test_run_agent_timed_doubles_the_budget_on_starvation(monkeypatch: pytest.MonkeyPatch):
    seen: list[tuple[object, object]] = []

    async def fake_execute(agent: Agent[object, object], prompt: str, *, usage: RunUsage, **kw):
        settings = agent.model_settings if isinstance(agent.model_settings, dict) else {}
        seen.append((settings.get("max_tokens"), settings.get("timeout")))
        if len(seen) == 1:
            raise _starved(settings.get("max_tokens"))
        return SimpleNamespace(output="done", usage=None)

    monkeypatch.setattr(agents_mod, "run_agent_execute", fake_execute)
    agent: Agent[None, str] = Agent(
        _function_model(lambda messages, info: ModelResponse(parts=[TextPart("done")])),
        model_settings={"max_tokens": 1000, "timeout": 120.0},
    )
    res, usage = await run_agent_timed(
        agent, "go", step_name="mo_grader", model_name="m", repair_message="no"
    )
    assert res.output == "done"
    assert seen == [(1000, 120.0), (2000, pytest.approx(60.0 + 2000 / 18.0, abs=0.001))]
    assert usage["step"] == "mo_grader"


async def test_capacity_waits_are_not_recorded_as_model_failure(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
):
    recorded: list[str] = []

    def fake_record(*args, **kwargs) -> None:
        recorded.append(kwargs.get("step_name", ""))

    monkeypatch.setattr(agents_mod, "record_model_failure", fake_record)
    attempts = {"n": 0}

    async def fake_execute(agent: Agent[object, object], prompt: str, *, usage: RunUsage, **kw):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise _busy()
        return SimpleNamespace(output="done", usage=None)

    monkeypatch.setattr(agents_mod, "run_agent_execute", fake_execute)
    agent: Agent[None, str] = Agent(_function_model(lambda messages, info: ModelResponse(parts=[])))
    failure_ctx = {"database_url": "postgresql://unused", "run_id": "r"}
    res, _usage = await run_agent_timed(
        agent,
        "go",
        step_name="explain_divide",
        model_name="m",
        repair_message="no",
        failure_ctx=failure_ctx,
    )
    assert res.output == "done"
    assert recorded == []  # the two 429 waits never reached the failure record

    # Giving up for good records exactly one failure.
    async def always_busy(agent, prompt, *, usage, **kw):
        raise _busy()

    monkeypatch.setattr(agents_mod, "run_agent_execute", always_busy)
    with pytest.raises(ModelRateLimitError):
        await run_agent_timed(
            agent,
            "go",
            step_name="explain_divide",
            model_name="m",
            repair_message="no",
            failure_ctx=failure_ctx,
        )
    assert recorded == ["explain_divide"]


# ---------------------------------------------------------------------------
# Over the wire: what the request carries, and a real 429 with Retry-After


def _sse_answer(text: str) -> bytes:
    chunks = [
        "data: "
        + json.dumps(
            {
                "id": "1",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": text},
                        "finish_reason": "stop",
                    }
                ],
            }
        )
        + "\n\n",
        "data: "
        + json.dumps(
            {
                "id": "1",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "m",
                "choices": [],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            }
        )
        + "\n\n",
        "data: [DONE]\n\n",
    ]
    return "".join(chunks).encode()


def _mock_model(handler) -> OpenAIChatModel:
    client = AsyncOpenAI(
        api_key="x",
        base_url="http://mock/v1",
        max_retries=0,  # the SDK must not retry under the wrapper's backoff
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return OpenAIChatModel("m", provider=OpenAIProvider(openai_client=client))


async def test_the_request_carries_reasoning_effort_and_the_completion_budget():
    # The deployed app starved at effort="none" once; the research note could not
    # reproduce it. This pins what the client actually sends per call site, so a
    # server-side deviation is what is left when it happens again.
    seen_bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(req.content))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=_sse_answer("hello")
        )

    agent: Agent[None, str] = Agent(
        _mock_model(handler),
        output_type=str,
        retries=0,
        model_settings=build_model_settings(effort="none", max_tokens=1500),
    )
    res, _usage = await run_agent_timed(
        agent, "go", step_name="screen_words", model_name="m", repair_message="no"
    )
    assert res.output == "hello"
    body = seen_bodies[0]
    assert body.get("reasoning_effort") == "none"
    assert body.get("max_completion_tokens") == 1500


async def test_a_real_429_with_retry_after_is_waited_out_then_retried(waits: list[float]):
    requests_seen = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        requests_seen["n"] += 1
        if requests_seen["n"] == 1:
            return httpx.Response(
                429,
                headers={"content-type": "application/json", "Retry-After": "7"},
                json={"error": {"message": "backend at capacity", "type": "rate_limit_exceeded"}},
            )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=_sse_answer("hello")
        )

    agent: Agent[None, str] = Agent(
        _mock_model(handler),
        output_type=str,
        retries=0,
        model_settings=build_model_settings(effort="none", max_tokens=1500),
    )
    res, _usage = await run_agent_timed(
        agent, "go", step_name="explain_pick", model_name="m", repair_message="no"
    )
    assert res.output == "hello"
    assert requests_seen["n"] == 2
    # A Retry-After shorter than the ladder rung does not shorten it (the endpoint
    # sends Retry-After: 1 when at capacity); a longer one would lengthen it.
    assert len(waits) == 1 and waits[0] >= CAPACITY_BACKOFF_DELAYS_S[0]


# ---------------------------------------------------------------------------
# The advisory grader: a failed mo_grader must not fail the research run


def _mo_inputs():
    mo = MentalObjectSpec(
        summary="A lookup table remembers each token's meaning.",
        mechanism="Each token retrieves a vector by key.",
        picture="A library of cards.",
        maps_to=["card catalog"],
        breaks_at=["very large vocabularies"],
        viewer_can_predict=["a rare word gets its own card"],
    )
    comprehension = EngineerComprehension(
        what_is_stored_or_happening="Vectors are looked up by key.",
        why_it_helps="It keeps memory small.",
        unseen_example_prediction="A rare word gets a new card.",
    )
    return (
        "Explain per-layer embeddings.",
        ["Why small?"],
        [ClaimProposal(text="It stores vectors.")],
        mo,
        comprehension,
    )


async def test_mo_grader_failure_continues_with_a_warning_and_an_ungraded_result(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise _starved(6144)  # reasoning never finishes; every retry starves too

    set_model_override(lambda model_name, role_hint: _function_model(respond))
    goal, questions, claims, mo, comprehension = _mo_inputs()
    with caplog.at_level(logging.WARNING, logger="studio.director.agents_explore"):
        grade, usage = await run_mental_object_grader(
            goal, questions, claims, mo, comprehension, _runtime_models()
        )
    # Advisory per ADR 0007: the run continues, the result is marked ungraded.
    assert grade.passed is True
    assert "Ungraded" in grade.feedback
    assert usage == {}
    warnings = [
        r for r in caplog.records if r.levelno == logging.WARNING and "mo_grader" in r.getMessage()
    ]
    assert warnings, "the grader failure must be logged as a warning"


# ---------------------------------------------------------------------------
# explain: the same central wrapper serves the explain pipeline


async def test_explain_text_calls_retry_through_the_central_wrapper():
    from studio.director import explain as explain_mod

    attempts = {"n": 0}

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise _starved(4096)
        return ModelResponse(parts=[TextPart("the draft text")])

    set_model_override(lambda model_name, role_hint: _function_model(respond))
    explain_mod.set_explain_models_cfg(_runtime_models())
    try:
        text, usage = await explain_mod._run_text(
            agent_name="explain_draft",
            role_hint="explain_draft",
            system_prompt="sys",
            user_prompt="usr",
            effort="none",
            temperature=0.9,
            max_tokens=4096,
            timeout_s=240.0,
            failure_ctx=None,
        )
    finally:
        explain_mod.set_explain_models_cfg(None)
    assert text == "the draft text"
    assert attempts["n"] == 3
    assert usage["step"] == "explain_draft"
