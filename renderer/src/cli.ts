// CLI entry: process spool jobs once, a single job, or watch the spool directory.
import fs from "node:fs";
import path from "node:path";
import { loadConfig, type RendererConfig } from "./config.js";
import { cleanupStaleWorkDirs } from "./heartbeat.js";
import { jobSignature, processSpoolOnce, type RenderResult, renderJob } from "./renderer.js";

interface CliArgs {
  spool?: string;
  config?: string;
  job?: string;
  once: boolean;
  watch: boolean;
  json: boolean;
}

function parseArgs(argv: string[]): CliArgs {
  const args: CliArgs = { once: true, watch: false, json: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--spool") args.spool = argv[++i];
    else if (a === "--config") args.config = argv[++i];
    else if (a === "--job") args.job = argv[++i];
    else if (a === "--once") args.once = true;
    else if (a === "--watch") args.watch = true;
    else if (a === "--json") args.json = true;
    else if (a === "--help" || a === "-h") {
      console.log(
        "usage: renderer [--spool DIR] [--config FILE] [--once|--watch] [--job ID] [--json]",
      );
      process.exit(0);
    } else {
      throw new Error(`unknown argument ${a}`);
    }
  }
  if (args.watch) args.once = false;
  return args;
}

function logResult(result: RenderResult, json: boolean): void {
  if (json) {
    console.log(JSON.stringify(result));
    return;
  }
  const err = result.error ? ` error=${result.error.code}` : "";
  console.log(
    `[renderer] job=${result.job_id} state=${result.state}${err} total_ms=${result.timings.total_ms} frames=${result.outputs.frames.length}`,
  );
}

function signature(inDir: string, jobId: string): string {
  return jobSignature(inDir, jobId);
}

async function runWatch(config: RendererConfig, json: boolean): Promise<void> {
  const inDir = path.join(config.spool, "in");
  const seen = new Map<string, string>();
  const active = new Set<string>();
  const pending: string[] = [];
  let stopping = false;
  let wake: (() => void) | null = null;
  process.on("SIGINT", () => {
    stopping = true;
    wake?.();
  });
  process.on("SIGTERM", () => {
    stopping = true;
    wake?.();
  });
  const worker = async (): Promise<void> => {
    while (!stopping) {
      const id = pending.shift();
      if (id) {
        active.add(id);
        try {
          const result = await renderJob(config, id);
          logResult(result, json);
        } finally {
          active.delete(id);
        }
        continue;
      }
      await new Promise<void>((resolve) => {
        wake = resolve;
        setTimeout(resolve, config.poll_interval_ms);
      });
      wake = null;
    }
  };
  const workers = Array.from({ length: config.max_concurrent_jobs }, () => worker());
  const scan = (): void => {
    if (!fs.existsSync(inDir)) return;
    for (const entry of fs.readdirSync(inDir, { withFileTypes: true })) {
      if (!entry.isDirectory() || entry.name.startsWith(".")) continue;
      if (active.has(entry.name) || pending.includes(entry.name)) continue;
      const sig = signature(inDir, entry.name);
      if (seen.get(entry.name) === sig) continue;
      seen.set(entry.name, sig);
      pending.push(entry.name);
    }
  };
  scan();
  const tick = (): void => {
    scan();
    if (!stopping) setTimeout(tick, config.poll_interval_ms);
  };
  setTimeout(tick, config.poll_interval_ms);
  await Promise.all(workers);
}

async function main(): Promise<void> {
  const args = parseArgs(process.argv.slice(2));
  const config = loadConfig({ configPath: args.config });
  if (args.spool) config.spool = path.resolve(args.spool);
  cleanupStaleWorkDirs(config.spool);
  if (args.job) {
    const result = await renderJob(config, args.job);
    logResult(result, args.json);
    return;
  }
  if (args.watch) {
    await runWatch(config, args.json);
    return;
  }
  const summary = await processSpoolOnce(config);
  for (const result of summary.results) logResult(result, args.json);
  if (args.once && summary.processed.length === 0) {
    console.log("[renderer] no jobs in spool");
  }
}

main().catch((err) => {
  console.error(String(err instanceof Error ? (err.stack ?? err.message) : err));
  process.exit(1);
});
