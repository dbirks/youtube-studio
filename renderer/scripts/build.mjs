// Builds the Node worker/host from TypeScript and assembles the browser runtime.

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const build = path.join(root, "build");
fs.rmSync(build, { recursive: true, force: true });
fs.mkdirSync(build, { recursive: true });

function rewriteBrowserImports(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) rewriteBrowserImports(full);
    else if (entry.isFile() && entry.name.endsWith(".js")) {
      let src = fs.readFileSync(full, "utf8");
      src = src.replace(/from\s+["']three["']/g, 'from "/vendor/three.module.js"');
      src = src.replace(/from\s+["']@studio\/kit["']/g, 'from "/kit/index.js"');
      src = src.replace(/import\s+["']three["']/g, 'import "/vendor/three.module.js"');
      src = src.replace(/import\s+["']@studio\/kit["']/g, 'import "/kit/index.js"');
      fs.writeFileSync(full, src);
    }
  }
}

const tsc = spawnSync(
  process.execPath,
  [path.join(root, "node_modules/typescript/bin/tsc"), "-p", "tsconfig.build.json"],
  {
    cwd: root,
    stdio: "inherit",
  },
);
if (tsc.status !== 0) {
  console.error("tsc build failed");
  process.exit(tsc.status ?? 1);
}

function copy(from, to) {
  fs.mkdirSync(path.dirname(to), { recursive: true });
  fs.copyFileSync(from, to);
}

const threeBuild = path.join(root, "node_modules/three/build");
copy(path.join(threeBuild, "three.module.js"), path.join(build, "vendor/three.module.js"));
copy(path.join(threeBuild, "three.core.js"), path.join(build, "vendor/three.core.js"));
copy(
  path.join(
    root,
    "node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-600-normal.woff2",
  ),
  path.join(build, "fonts/ibm-plex-sans-600.woff2"),
);
copy(
  path.join(
    root,
    "node_modules/@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-500-normal.woff2",
  ),
  path.join(build, "fonts/ibm-plex-mono-500.woff2"),
);

fs.writeFileSync(path.join(build, "package.json"), JSON.stringify({ type: "module" }, null, 2));
fs.writeFileSync(
  path.join(build, "index.html"),
  `<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=1080, height=1920, initial-scale=1" />
    <title>studio renderer</title>
    <style>
      html, body { margin: 0; padding: 0; background: #120a1f; overflow: hidden; }
      #stage-wrap { position: relative; width: 1080px; height: 1920px; overflow: hidden; }
      #stage, #overlay { position: absolute; left: 0; top: 0; width: 1080px; height: 1920px; display: block; }
    </style>
  </head>
  <body>
    <div id="stage-wrap">
      <canvas id="stage" width="1080" height="1920"></canvas>
      <canvas id="overlay" width="1080" height="1920"></canvas>
    </div>
    <script type="module" src="/harness/page.js"></script>
  </body>
</html>
`,
);
rewriteBrowserImports(path.join(build, "kit"));
rewriteBrowserImports(path.join(build, "harness"));
fs.writeFileSync(
  path.join(build, "index.html"),
  fs.readFileSync(path.join(build, "index.html"), "utf8"),
);
console.log(`built ${build}`);
