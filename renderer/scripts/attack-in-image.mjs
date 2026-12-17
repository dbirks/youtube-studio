// In-image verification entry (ADR 0013). Lives only in the "attack" build
// stage of docker/renderer.Dockerfile; the delivered runtime image is
// unchanged. Run it with exactly the compose.yaml renderer security options
// (docs/deployment.md has the docker run line and the Kubernetes notes):
//   1. the full attack suite (scripts/attack.mjs) against the production
//      renderer inside this image,
//   2. one real final-mode demo render to MP4, checked with ffprobe and three
//      frames that must not be blank.
// Exits non-zero if any check fails. Not part of the render path.

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const workParent = process.env.RENDERER_ATTACK_WORK ?? "/tmp";
fs.mkdirSync(workParent, { recursive: true });
const work = fs.mkdtempSync(path.join(workParent, "attack-in-image-"));

const lines = [];
let failures = 0;
function check(name, ok, detail = "") {
  lines.push(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? ` -- ${detail}` : ""}`);
  if (!ok) failures++;
}

// ---- 0. sandbox preflight: the same bwrap invocation the entrypoint and the
// renderer code run. Without it every later check fails for the same opaque
// reason; this says it in plain words.
{
  const r = spawnSync(
    "bwrap",
    [
      "--ro-bind",
      "/usr",
      "/usr",
      "--ro-bind-try",
      "/lib64",
      "/lib64",
      "--ro-bind-try",
      "/lib",
      "/lib",
      "--dev",
      "/dev",
      "--proc",
      "/proc",
      "--unshare-all",
      "--die-with-parent",
      "--clearenv",
      "--setenv",
      "PATH",
      "/usr/bin:/bin",
      "/usr/bin/true",
    ],
    { encoding: "utf8", timeout: 10000, env: { PATH: "/usr/bin:/bin" } },
  );
  check(
    "bubblewrap sandbox preflight (bwrap --unshare-all ... true)",
    r.status === 0,
    r.status === 0 ? "ok" : `exit ${r.status}: ${(r.stderr || "").trim().split("\n")[0]}`,
  );
}

// ---- 1. the attack suite, unmodified, inside this image ----------------------
{
  const suite = spawnSync(process.execPath, [path.join(root, "scripts", "attack.mjs")], {
    stdio: "inherit",
    env: { ...process.env, RENDERER_ATTACK_WORK: work },
    timeout: 1800_000,
  });
  check(
    "attack suite (scripts/attack.mjs) passes inside the image",
    suite.status === 0,
    `exit ${suite.status}`,
  );
}

// ---- 2. one real render: demo -> MP4, checked with ffprobe + 3 frames -------
{
  const spool = path.join(work, "spool");
  for (const d of ["in", "out", "cancel"]) fs.mkdirSync(path.join(spool, d), { recursive: true });

  // The demo job helper ships in the image (docker/make-demo-job.mjs); from a
  // checkout it sits next to the Dockerfile.
  const makeJob = [
    path.join(root, "make-demo-job.mjs"),
    path.join(root, "..", "docker", "make-demo-job.mjs"),
  ].find((p) => fs.existsSync(p));
  if (!makeJob) {
    check("demo job helper found (make-demo-job.mjs)", false, "not found");
  } else {
    const made = spawnSync(process.execPath, [makeJob, "attack-demo"], {
      encoding: "utf8",
      timeout: 60_000,
      env: { ...process.env, RENDERER_SPOOL: spool },
    });
    check(
      "demo job created (bars-units, mode=final, 8 s)",
      made.status === 0,
      made.stderr?.trim().split("\n")[0] ?? "",
    );

    const rendered = spawnSync(
      process.execPath,
      [path.join(root, "build", "cli.js"), "--spool", spool, "--job", "attack-demo", "--json"],
      { encoding: "utf8", cwd: root, timeout: 900_000 },
    );
    const jsonLine = (rendered.stdout ?? "")
      .split("\n")
      .filter((l) => l.trimStart().startsWith("{"))
      .pop();
    let result = null;
    try {
      result = jsonLine ? JSON.parse(jsonLine) : null;
    } catch {
      result = null;
    }
    check(
      "demo render completes (state=done, inside the bubblewrap sandbox)",
      result?.state === "done",
      result
        ? `${result.state} ${result.error?.code ?? ""}`
        : ((rendered.stderr ?? "").trim().split("\n")[0] ?? `exit ${rendered.status}`),
    );

    // outputs.video is relative to the job's out directory (spool/out/<id>).
    const rawVideo = result?.outputs?.video;
    const video =
      rawVideo &&
      (path.isAbsolute(rawVideo) ? rawVideo : path.join(spool, "out", "attack-demo", rawVideo));
    if (result?.state === "done" && video && fs.existsSync(video)) {
      // ffprobe: h264 video + aac audio, sane duration and frame count.
      const probe = spawnSync(
        "ffprobe",
        ["-v", "error", "-of", "json", "-show_streams", "-show_format", video],
        { encoding: "utf8", timeout: 60_000 },
      );
      let streams = [];
      try {
        streams = JSON.parse(probe.stdout).streams ?? [];
      } catch {
        streams = [];
      }
      const v = streams.find((s) => s.codec_type === "video");
      const a = streams.find((s) => s.codec_type === "audio");
      check(
        "ffprobe: h264 video stream",
        v?.codec_name === "h264" && Number(v.width) > 0 && Number(v.height) > 0,
        v ? `${v.codec_name} ${v.width}x${v.height}` : "no video stream",
      );
      check(
        "ffprobe: aac audio stream",
        a?.codec_name === "aac",
        a ? a.codec_name : "no audio stream",
      );
      check(
        "ffprobe: ~8 s, 240 frames at 30/1",
        v &&
          Math.abs(
            Number(v.avg_frame_rate.split("/")[0]) / (v.avg_frame_rate.split("/")[1] || 1) - 30,
          ) < 0.5 &&
          Math.abs(Number(JSON.parse(probe.stdout).format.duration) - 8) < 0.5,
        v ? `${v.avg_frame_rate} fps, ${JSON.parse(probe.stdout).format.duration} s` : "",
      );

      // Three frames (15%, 50%, 85% of the duration) must not be blank:
      // decode to raw gray and require real pixel variance.
      const duration = Number(JSON.parse(probe.stdout).format.duration);
      let framesOk = 0;
      const frameDetail = [];
      for (const frac of [0.15, 0.5, 0.85]) {
        const t = (duration * frac).toFixed(3);
        const f = spawnSync(
          "ffmpeg",
          [
            "-v",
            "error",
            "-ss",
            t,
            "-i",
            video,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
          ],
          { maxBuffer: 16 * 1024 * 1024, timeout: 60_000 },
        );
        const buf = f.stdout;
        let mean = 0;
        let variance = 0;
        if (Buffer.isBuffer(buf) && buf.length > 0) {
          for (const b of buf) mean += b;
          mean /= buf.length;
          for (const b of buf) variance += (b - mean) * (b - mean);
          variance /= buf.length;
        }
        const stddev = Math.sqrt(variance);
        const ok = stddev > 2;
        if (ok) framesOk++;
        frameDetail.push(
          `t=${t}s mean=${mean.toFixed(1)} stddev=${stddev.toFixed(1)}${ok ? "" : " BLANK"}`,
        );
      }
      check(
        "three sampled frames are not blank (stddev > 2)",
        framesOk === 3,
        frameDetail.join("; "),
      );
    } else {
      check("demo render produced video.mp4", false, video ?? "no video output");
    }
  }
}

fs.rmSync(work, { recursive: true, force: true });
console.log(lines.join("\n"));
console.log(`\n${lines.length - failures}/${lines.length} checks passed`);
process.exitCode = failures > 0 ? 1 : 0;
