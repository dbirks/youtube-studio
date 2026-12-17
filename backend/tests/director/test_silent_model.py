"""A model answer that stops in the middle must not leave a project "researching" for ever."""

import asyncio
import json
import uuid

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage

from studio.director import agents, agents_explore
from studio.director.config import RuntimeModels
from studio.director.schemas import PlanTask
from studio.director.tools import ChildToolDeps


def _piece(content: str, finish: str | None = None) -> bytes:
    choice = {
        "index": 0,
        "delta": {"role": "assistant", "content": content},
        "finish_reason": finish,
    }
    data = {
        "id": "1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [choice],
    }
    return f"data: {json.dumps(data)}\n\n".encode()


class _Answer(httpx.AsyncByteStream):
    def __init__(self, pieces: list[bytes], pause_s: float, silent_after: bool):
        self.pieces, self.pause_s, self.silent_after = pieces, pause_s, silent_after

    async def __aiter__(self):
        for piece in self.pieces:
            yield piece
            await asyncio.sleep(self.pause_s)
        if self.silent_after:
            await asyncio.Event().wait()
        yield b"data: [DONE]\n\n"


def _model(answers: list[_Answer]) -> tuple[OpenAIChatModel, dict[str, int]]:
    calls = {"n": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        answer = answers[min(calls["n"], len(answers) - 1)]
        calls["n"] += 1
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=answer)

    client = AsyncOpenAI(
        base_url="http://model.test/v1",
        api_key="x",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return OpenAIChatModel("m", provider=OpenAIProvider(openai_client=client)), calls


def _silent() -> _Answer:
    return _Answer([_piece("The first ")], 0.0, silent_after=True)


def _whole() -> _Answer:
    return _Answer([_piece("All "), _piece("there.", "stop")], 0.0, silent_after=False)


async def test_a_silent_answer_is_given_up(monkeypatch):
    monkeypatch.setattr(agents, "STREAM_SILENCE_S", 0.4)
    model, _ = _model([_silent()])
    with pytest.raises(agents.ModelConnectionStalled):
        await asyncio.wait_for(
            agents.run_agent_execute(Agent(model), "Go.", usage=RunUsage()), timeout=10
        )


async def test_a_slow_answer_that_keeps_coming_is_read_to_the_end(monkeypatch):
    monkeypatch.setattr(agents, "STREAM_SILENCE_S", 0.5)
    slow = _Answer([_piece("a")] * 7 + [_piece("b", "stop")], 0.15, silent_after=False)
    model, _ = _model([slow])
    result = await asyncio.wait_for(
        agents.run_agent_execute(Agent(model), "Go.", usage=RunUsage()), timeout=10
    )
    assert result.output == "a" * 7 + "b"


async def test_a_research_task_tries_again_after_a_silent_answer(monkeypatch, database_url):
    monkeypatch.setattr(agents, "STREAM_SILENCE_S", 0.4)
    monkeypatch.setattr(agents_explore.random, "uniform", lambda _a, _b: -5.0)
    model, calls = _model([_silent(), _whole()])
    monkeypatch.setattr(agents_explore, "build_chat_model", lambda *_a, **_k: model)
    deps = ChildToolDeps(
        database_url=database_url,
        run_id=uuid.uuid4(),
        project_id=None,
        task_id=None,
        capabilities=frozenset(),
        task_title="A task",
    )
    spec = PlanTask(title="A task", goal="Know it", instructions="Look", expected_artifact="A note")
    models = RuntimeModels("m", "m", "m", "m", "m", "http://model.test/v1", "x")
    summary, _usage = await asyncio.wait_for(
        agents_explore.run_child_task_agent(spec, deps, "m", models), timeout=20
    )
    assert calls["n"] == 2
    assert summary == "All there."
