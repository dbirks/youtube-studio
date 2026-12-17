"""render(): spool submission by atomic rename, result adoption, job ids from
the input hash, cancel, deadline, failure codes, SIGKILL restart and two
workers at once - all against the fake renderer's spool protocol."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

from studio.production.media.render import (
    JobCue,
    JobScene,
    RenderDeadlineError,
    RenderJob,
    RenderJobError,
    canonical_job_bytes,
    compute_input_sha,
    render,
    sha256_bytes,
    validate_render_job,
)

from .fake_inference import tone_pcm, wav_bytes

BACKEND = Path(__file__).resolve().parent.parent.parent
FAKE_RENDERER = BACKEND / "tests" / "production" / "fake_renderer.py"
WORKER = BACKEND / "tests" / "production" / "workers" / "worker_render.py"

SCENE_CODE = "export default { name: 'demo', duration: 2000 };\n"
NARRATION_BYTES = wav_bytes(tone_pcm(1.0))


def make_job(duration_ms: int = 2000) -> RenderJob:
    return RenderJob(
        duration_ms=duration_ms,
        seed=1.0,
        scenes=[JobScene(id="a", title="A", start_ms=0, end_ms=duration_ms)],
        cues=[JobCue(start_ms=100, end_ms=duration_ms - 100, text="hello world")],
        markers={"m": duration_ms / 2},
    )


def write_inputs(tmp_path: Path, job: RenderJob | None = None) -> dict:
    job = job if job is not None else make_job()
    job_path = tmp_path / "job.json"
    job_path.write_text(job.model_dump_json(), encoding="utf-8")
    scene_path = tmp_path / "scene.ts"
    scene_path.write_text(SCENE_CODE, encoding="utf-8")
    narration_path = tmp_path / "narration.wav"
    narration_path.write_bytes(NARRATION_BYTES)
    return {
        "job": job,
        "job_path": job_path,
        "scene_path": scene_path,
        "narration_path": narration_path,
    }


def start_fake_renderer(
    spool: Path,
    *,
    delay_ms: int = 0,
    fail_code: str | None = None,
    hold_file: Path | None = None,
    log: Path | None = None,
) -> subprocess.Popen:
    cmd = [
        "uv",
        "run",
        "python",
        str(FAKE_RENDERER),
        "--spool",
        str(spool),
        "--delay-ms",
        str(delay_ms),
        "--poll-ms",
        "30",
    ]
    if fail_code:
        cmd += ["--fail-code", fail_code]
    if hold_file is not None:
        cmd += ["--hold-file", str(hold_file)]
    if log is not None:
        cmd += ["--log", str(log)]
    return subprocess.Popen(
        cmd, cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )


def run_render_worker(
    inputs: dict,
    spool: Path,
    *,
    mode: str = "final",
    deadline: float = 60.0,
    timeout: float = 120.0,
) -> tuple[dict, int]:
    cmd = [
        "uv",
        "run",
        "python",
        str(WORKER),
        "--job",
        str(inputs["job_path"]),
        "--mode",
        mode,
        "--scene",
        str(inputs["scene_path"]),
        "--narration",
        str(inputs["narration_path"]),
        "--spool",
        str(spool),
        "--deadline",
        str(deadline),
    ]
    proc = subprocess.run(cmd, cwd=BACKEND, capture_output=True, text=True, timeout=timeout)
    assert proc.stdout.strip(), proc.stderr
    return json.loads(proc.stdout), proc.returncode


async def test_job_id_comes_from_the_input_hash(tmp_path):
    inputs = write_inputs(tmp_path)
    job_bytes = canonical_job_bytes(inputs["job"], "final")
    hashes = {
        "job_json": sha256_bytes(job_bytes),
        "scene_ts": sha256_bytes(SCENE_CODE.encode("utf-8")),
        "narration_wav": sha256_bytes(NARRATION_BYTES),
        "assets": {},
    }
    expected_id = "job-" + compute_input_sha(hashes)
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool)
    try:
        outcome = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
        )
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert outcome.job_id == expected_id
    # The job directory holds exactly the contract files.
    job_dir = spool / "in" / expected_id
    assert sorted(p.name for p in job_dir.iterdir()) == ["job.json", "narration.wav", "scene.ts"]
    assert (job_dir / "job.json").read_bytes() == job_bytes


async def test_different_inputs_get_different_job_ids(tmp_path):
    inputs = write_inputs(tmp_path)
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool)
    try:
        first = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
        )
        second = await render(
            inputs["job"],
            "preview",  # different mode -> different job.json -> different id
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
        )
        third = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE + " // changed\n",
            narration_path=inputs["narration_path"],
            spool=spool,
        )
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert len({first.job_id, second.job_id, third.job_id}) == 3


async def test_render_done_and_rerun_adopts_the_result(tmp_path):
    inputs = write_inputs(tmp_path)
    spool = tmp_path / "spool"
    log = tmp_path / "renderer.log"
    renderer = start_fake_renderer(spool, delay_ms=100, log=log)
    try:
        outcome = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
        )
        assert outcome.state == "done"
        assert outcome.error_code is None
        assert (spool / "out" / outcome.job_id / "result.json").exists()
        # A rerun adopts the stored result; the renderer processes the job once.
        again = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
        )
        assert again.job_id == outcome.job_id
        assert again.state == "done"
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert log.read_text().split() == [outcome.job_id]


@pytest.mark.parametrize(
    "code", ["scene_runtime_error", "ffmpeg_failed", "render_timeout", "invalid_job"]
)
async def test_renderer_failure_codes_are_returned(tmp_path, code):
    inputs = write_inputs(tmp_path)
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool, fail_code=code)
    try:
        outcome = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
        )
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert outcome.state == "failed"
    assert outcome.error_code == code


async def test_cancel_writes_the_marker_and_returns_cancelled(tmp_path):
    inputs = write_inputs(tmp_path)
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool, delay_ms=2500)
    cancel = asyncio.Event()

    async def set_cancel():
        await asyncio.sleep(0.3)
        cancel.set()

    try:
        task = asyncio.create_task(set_cancel())
        outcome = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
            deadline_s=10.0,
            cancel=cancel,
        )
        await task
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert outcome.state == "cancelled"
    assert outcome.error_code == "cancelled"
    assert (spool / "cancel" / outcome.job_id).exists()


async def test_deadline_raises_and_a_later_call_adopts_the_job(tmp_path):
    inputs = write_inputs(tmp_path)
    spool = tmp_path / "spool"
    hold = tmp_path / "hold"
    hold.write_text("")
    log = tmp_path / "renderer.log"
    renderer = start_fake_renderer(spool, hold_file=hold, log=log)
    try:
        with pytest.raises(RenderDeadlineError) as excinfo:
            await render(
                inputs["job"],
                "final",
                scene_code=SCENE_CODE,
                narration_path=inputs["narration_path"],
                spool=spool,
                deadline_s=0.5,
                poll_interval_s=0.1,
            )
        job_id = excinfo.value.job_id
        # While held, the renderer has processed nothing yet.
        assert not log.exists() or not log.read_text().strip()
        # Release the renderer: the job it was holding now completes, and a
        # new render() call adopts it instead of starting a second job.
        hold.unlink()

        def _wait_for_result() -> None:
            result_path = spool / "out" / job_id / "result.json"
            deadline = time.time() + 10
            while time.time() < deadline and not result_path.exists():
                time.sleep(0.05)

        await asyncio.to_thread(_wait_for_result)
        outcome = await render(
            inputs["job"],
            "final",
            scene_code=SCENE_CODE,
            narration_path=inputs["narration_path"],
            spool=spool,
            deadline_s=10.0,
        )
        assert outcome.job_id == job_id
        assert outcome.state == "done"
        assert len(list((spool / "in").iterdir())) == 1  # never a second job
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert log.read_text().split() == [job_id]


def test_render_worker_survives_sigkill_and_restarts_cleanly(tmp_path):
    inputs = write_inputs(tmp_path)
    spool = tmp_path / "spool"
    hold = tmp_path / "hold"
    hold.write_text("")
    log = tmp_path / "renderer.log"
    renderer = start_fake_renderer(spool, hold_file=hold, log=log)
    try:
        # Worker 1 submits the job and waits; the renderer is held, so the
        # worker is still inside render() when it gets killed.
        cmd = [
            "uv",
            "run",
            "python",
            str(WORKER),
            "--job",
            str(inputs["job_path"]),
            "--mode",
            "final",
            "--scene",
            str(inputs["scene_path"]),
            "--narration",
            str(inputs["narration_path"]),
            "--spool",
            str(spool),
            "--deadline",
            "60",
        ]
        proc = subprocess.Popen(
            cmd, cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        deadline = time.time() + 30
        in_dir = spool / "in"
        while time.time() < deadline:
            if in_dir.is_dir() and any(in_dir.iterdir()):
                break
            time.sleep(0.05)
        else:
            proc.kill()
            pytest.fail("worker never placed the job in the spool")
        proc.kill()
        proc.wait(timeout=10)
        # No partial job directory and no temporary spew.
        assert not list(spool.glob("in/.tmp-*"))
        job_dirs = [p for p in in_dir.iterdir() if not p.name.startswith(".")]
        assert len(job_dirs) == 1

        # Worker 2 (a restart) adopts the running job: the renderer was held,
        # is released, and processes the job exactly once.
        hold.unlink()
        summary, returncode = run_render_worker(inputs, spool, deadline=60.0)
        assert returncode == 0
        assert summary["deadline"] is False
        assert summary["state"] == "done"
        assert len(job_dirs) == 1  # still exactly one job directory
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert log.read_text().split() == [job_dirs[0].name]


def test_two_workers_at_once_share_one_job(tmp_path):
    inputs = write_inputs(tmp_path)
    spool = tmp_path / "spool"
    log = tmp_path / "renderer.log"
    renderer = start_fake_renderer(spool, delay_ms=400, log=log)
    try:
        cmd = [
            "uv",
            "run",
            "python",
            str(WORKER),
            "--job",
            str(inputs["job_path"]),
            "--mode",
            "final",
            "--scene",
            str(inputs["scene_path"]),
            "--narration",
            str(inputs["narration_path"]),
            "--spool",
            str(spool),
            "--deadline",
            "60",
        ]
        procs = [
            subprocess.Popen(
                cmd, cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            for _ in range(2)
        ]
        summaries = []
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=120)
            assert proc.returncode == 0, stderr
            summaries.append(json.loads(stdout))
    finally:
        renderer.terminate()
        renderer.wait(timeout=10)
    assert summaries[0]["job_id"] == summaries[1]["job_id"]
    assert summaries[0]["state"] == summaries[1]["state"] == "done"
    in_dirs = [p for p in (spool / "in").iterdir() if not p.name.startswith(".")]
    assert len(in_dirs) == 1
    assert log.read_text().split() == [summaries[0]["job_id"]]


def test_invalid_jobs_are_plain_sentences():
    with pytest.raises(RenderJobError) as excinfo:
        validate_render_job(make_job(duration_ms=50), "final")
    assert any(
        "duration_ms must be an integer in [100, 120000]" in m for m in excinfo.value.messages
    )
    with pytest.raises(RenderJobError) as excinfo:
        validate_render_job(make_job(), "snapshot")
    assert any("mode must be 'preview' or 'final'" in m for m in excinfo.value.messages)
    job = make_job()
    job.scenes[0].end_ms = job.duration_ms + 1
    with pytest.raises(RenderJobError) as excinfo:
        validate_render_job(job, "final")
    assert any("0 <= start_ms < end_ms <= duration_ms" in m for m in excinfo.value.messages)
