// Local static server (loopback only) used inside the render sandbox.

import fs from "node:fs";
import http from "node:http";
import path from "node:path";

const MIME: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".png": "image/png",
  ".json": "application/json; charset=utf-8",
};

export const CSP = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self'",
  "connect-src 'self'",
  "media-src 'self' blob:",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join("; ");

export interface ServerRoots {
  runtimeDir: string;
  inputDir: string;
  sceneDir: string;
}

export interface StaticServer {
  server: http.Server;
  port: number;
  origin: string;
  close(): Promise<void>;
}

function send(
  res: http.ServerResponse,
  status: number,
  body: string,
  headers: Record<string, string> = {},
): void {
  res.writeHead(status, { "content-type": "text/plain; charset=utf-8", ...headers });
  res.end(body);
}

function serveFile(res: http.ServerResponse, file: string, method: string): void {
  fs.readFile(file, (err, data) => {
    if (err) {
      send(res, 404, "not found");
      return;
    }
    res.writeHead(200, {
      "content-type": MIME[path.extname(file)] || "application/octet-stream",
      "cache-control": "no-store",
      "content-security-policy": CSP,
    });
    res.end(method === "HEAD" ? undefined : data);
  });
}

function resolveWithin(root: string, rel: string): string | null {
  const resolved = path.resolve(root, `.${rel}`);
  const rootResolved = path.resolve(root);
  if (resolved !== rootResolved && !resolved.startsWith(rootResolved + path.sep)) return null;
  return resolved;
}

export async function startStaticServer(roots: ServerRoots, port = 0): Promise<StaticServer> {
  const { runtimeDir, inputDir, sceneDir } = roots;
  const server = http.createServer((req, res) => {
    if (req.method !== "GET" && req.method !== "HEAD") {
      send(res, 405, "method not allowed");
      return;
    }
    let url: URL;
    try {
      url = new URL(req.url || "/", "http://127.0.0.1");
    } catch {
      send(res, 400, "bad request");
      return;
    }
    const rel = decodeURIComponent(url.pathname);
    if (rel === "/" || rel === "" || rel === "/index.html") {
      serveFile(res, path.join(runtimeDir, "index.html"), req.method);
      return;
    }
    if (rel === "/job.json") {
      serveFile(res, path.join(inputDir, "job.json"), req.method);
      return;
    }
    if (rel === "/scene/scene.js") {
      serveFile(res, path.join(sceneDir, "scene.js"), req.method);
      return;
    }
    const prefixes: [string, string][] = [
      ["/harness/", runtimeDir],
      ["/kit/", runtimeDir],
      ["/shared/", runtimeDir],
      ["/vendor/", runtimeDir],
      ["/fonts/", runtimeDir],
      ["/assets/", path.join(inputDir, "assets")],
    ];
    for (const [prefix, root] of prefixes) {
      if (rel.startsWith(prefix)) {
        const sub =
          prefix === "/assets/" ? rel.slice(prefix.length - 1) : rel.slice("/".length - 1);
        const resolved = resolveWithin(root, sub.startsWith("/") ? sub : `/${sub}`);
        if (!resolved) {
          send(res, 403, "forbidden");
          return;
        }
        serveFile(res, resolved, req.method);
        return;
      }
    }
    send(res, 404, "not found");
  });
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", () => resolve());
  });
  const addr = server.address();
  if (!addr || typeof addr === "string") throw new Error("static server has no port");
  return {
    server,
    port: addr.port,
    origin: `http://127.0.0.1:${addr.port}`,
    close(): Promise<void> {
      return new Promise((resolve) => server.close(() => resolve()));
    },
  };
}
