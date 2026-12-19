"""A healthy but slow model must have time to write everything it is allowed to write."""

import json

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent, ModelRetry, PromptedOutput
from pydantic_ai.exceptions import OutputTokenLimitExceeded
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage

from studio.director.agents import run_agent_execute
from studio.director.config import (
    REASONING_TOKEN_FLOOR,
    build_model_settings,
    is_reasoning_starved_error,
    run_with_doubled_budget,
)
from studio.director.schemas import DistinctnessJudgment


@pytest.mark.parametrize("max_tokens", [4096, 8192, 16384])
def test_timeout_covers_the_whole_answer_at_half_the_measured_speed(max_tokens):
    settings = build_model_settings(max_tokens=max_tokens, timeout_s=120.0)
    assert settings["timeout"] >= max_tokens / 18.0


def test_a_longer_explicit_timeout_is_kept():
    assert build_model_settings(max_tokens=100, timeout_s=500.0)["timeout"] == 500.0


def test_reasoning_gets_a_completion_budget_floor_when_effort_is_on():
    # qwen4 reasons against the completion budget whenever reasoning is on; a small
    # check budget can be used up by thinking before any answer (measured 2026-12-19).
    settings = build_model_settings(effort="low", max_tokens=2048)
    assert settings["max_tokens"] == REASONING_TOKEN_FLOOR
    assert settings["timeout"] >= REASONING_TOKEN_FLOOR / 18.0


def test_a_budget_above_the_floor_is_kept():
    assert build_model_settings(effort="low", max_tokens=12288)["max_tokens"] == 12288


def test_effort_none_keeps_the_small_check_budget():
    # The endpoint turns reasoning off for effort="none" (reasoning tokens 0 in
    # every measured call, 2026-12-19), so a small check keeps its own budget.
    assert build_model_settings(effort="none", max_tokens=800)["max_tokens"] == 800


def test_a_reasoning_starved_answer_is_recognised():
    assert is_reasoning_starved_error(
        OutputTokenLimitExceeded(
            "Model token limit (1500) exceeded before any response was generated."
        )
    )
    # The endpoint's own wording, surfaced as a plain error by another transport.
    assert is_reasoning_starved_error(
        RuntimeError("Model token limit (800) exceeded before any response was generated.")
    )
    assert not is_reasoning_starved_error(RuntimeError("backend at capacity"))


async def test_a_starved_answer_is_retried_once_with_double_the_budget():
    budgets: list[int] = []

    async def factory(budget: int) -> str:
        budgets.append(budget)
        if len(budgets) == 1:
            raise OutputTokenLimitExceeded("Model token limit (1500) exceeded before any response.")
        return "ok"

    assert await run_with_doubled_budget(factory, budget=1500) == "ok"
    assert budgets == [1500, 3000]


async def test_a_second_starvation_ends_the_step():
    budgets: list[int] = []

    async def factory(budget: int) -> str:
        budgets.append(budget)
        raise OutputTokenLimitExceeded("Model token limit exceeded before any response.")

    with pytest.raises(OutputTokenLimitExceeded):
        await run_with_doubled_budget(factory, budget=1500)
    assert budgets == [1500, 3000]  # retried once, then raised


async def test_any_other_error_is_not_retried():
    budgets: list[int] = []

    async def factory(budget: int) -> str:
        budgets.append(budget)
        raise RuntimeError("backend at capacity")

    with pytest.raises(RuntimeError):
        await run_with_doubled_budget(factory, budget=1500)
    assert budgets == [1500]


async def test_openai_model_streams_with_retries_and_usage():
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = (
            '{"all_distinct": false, "reason": "bad"}'
            if calls["n"] == 1
            else '{"all_distinct": true, "reason": "ok"}'
        )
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
                            "delta": {"role": "assistant", "content": body},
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
                    "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
                }
            )
            + "\n\n",
            "data: [DONE]\n\n",
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(chunks).encode(),
        )

    client = AsyncOpenAI(
        api_key="x",
        base_url="http://mock/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    model = OpenAIChatModel("m", provider=OpenAIProvider(openai_client=client))
    agent = Agent(model, output_type=PromptedOutput(DistinctnessJudgment), retries=2)

    @agent.output_validator
    def _v(ctx, out: DistinctnessJudgment) -> DistinctnessJudgment:
        if not out.all_distinct:
            raise ModelRetry("retry")
        return out

    usage = RunUsage()
    res = await run_agent_execute(agent, "go", usage=usage)
    assert res.output.all_distinct is True
    assert calls["n"] == 2
    assert usage.input_tokens == 24
    assert usage.output_tokens == 12
