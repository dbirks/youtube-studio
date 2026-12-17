"""A healthy but slow model must have time to write everything it is allowed to write."""

import json

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent, ModelRetry, PromptedOutput
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage

from studio.director.agents import run_agent_execute
from studio.director.config import build_model_settings
from studio.director.schemas import DistinctnessJudgment


@pytest.mark.parametrize("max_tokens", [4096, 8192, 16384])
def test_timeout_covers_the_whole_answer_at_half_the_measured_speed(max_tokens):
    settings = build_model_settings(max_tokens=max_tokens, timeout_s=120.0)
    assert settings["timeout"] >= max_tokens / 18.0


def test_a_longer_explicit_timeout_is_kept():
    assert build_model_settings(max_tokens=100, timeout_s=500.0)["timeout"] == 500.0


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
