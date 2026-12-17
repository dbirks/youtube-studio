// Scene type-checking and policy enforcement before any sandboxed execution.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as ts from "typescript";

const RENDERER_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ALLOWED_IMPORTS = new Set(["three", "@studio/kit"]);
const FORBIDDEN_GLOBALS = new Set([
  "Date",
  "performance",
  "requestAnimationFrame",
  "cancelAnimationFrame",
  "setTimeout",
  "clearTimeout",
  "setInterval",
  "clearInterval",
  "setImmediate",
  "clearImmediate",
  "queueMicrotask",
  "fetch",
  "XMLHttpRequest",
  "WebSocket",
  "EventSource",
  "Worker",
  "SharedWorker",
  "importScripts",
  "caches",
  "localStorage",
  "sessionStorage",
  "indexedDB",
  "navigator",
  "document",
  "window",
  "self",
  "globalThis",
  "process",
  "require",
  "location",
  "history",
  "crypto",
  "Image",
  "AudioContext",
  "eval",
  "Function",
]);

export interface SceneCompileError {
  code: string;
  message: string;
  line: number;
  column: number;
  scene_line: string;
}

export type SceneCompileResult =
  { ok: true; js: string; errors: [] } | { ok: false; errors: SceneCompileError[] };

function explicitError(
  sourceFile: ts.SourceFile,
  node: ts.Node,
  code: string,
  message: string,
): SceneCompileError {
  const start = node.getStart(sourceFile);
  const { line, character } = ts.getLineAndCharacterOfPosition(sourceFile, start);
  return {
    code,
    message: `scene.ts:${line + 1}:${character + 1}: ${message}`,
    line: line + 1,
    column: character + 1,
    scene_line: `scene.ts:${line + 1}:${character + 1}`,
  };
}

function scanPolicy(source: string): SceneCompileError[] {
  const sf = ts.createSourceFile(
    "scene.ts",
    source,
    ts.ScriptTarget.ES2022,
    true,
    ts.ScriptKind.TS,
  );
  const errors: SceneCompileError[] = [];
  const add = (node: ts.Node, code: string, message: string): void => {
    errors.push(explicitError(sf, node, code, message));
  };
  const visit = (node: ts.Node): void => {
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
      const spec = node.moduleSpecifier;
      if (spec && ts.isStringLiteralLike(spec)) {
        const name = spec.text;
        if (!ALLOWED_IMPORTS.has(name)) {
          add(
            spec,
            "scene_import_rejected",
            `imports are limited to 'three' and '@studio/kit' (found '${name}')`,
          );
        }
      }
    } else if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
      add(
        node.expression,
        "scene_import_rejected",
        "dynamic import() is not allowed; use static imports from 'three' or '@studio/kit'",
      );
    } else if (ts.isImportTypeNode(node)) {
      add(
        node,
        "scene_import_rejected",
        "import type expressions are not allowed; use a static import",
      );
    } else if (ts.isImportEqualsDeclaration(node)) {
      add(node, "scene_import_rejected", "import = require is not allowed");
    } else if (ts.isPropertyAccessExpression(node)) {
      if (
        ts.isIdentifier(node.expression) &&
        node.expression.text === "Math" &&
        node.name.text === "random"
      ) {
        add(
          node,
          "scene_forbidden_api",
          "Math.random() is unseeded; use k.random(index) or k.randomKey(key)",
        );
      }
    } else if (ts.isIdentifier(node)) {
      if (FORBIDDEN_GLOBALS.has(node.text)) {
        const parent = node.parent;
        const isPropertyName =
          (ts.isPropertyAccessExpression(parent) && parent.name === node) ||
          (ts.isPropertyAssignment(parent) && parent.name === node) ||
          (ts.isPropertySignature(parent) && parent.name === node) ||
          (ts.isMethodDeclaration(parent) && parent.name === node);
        if (!isPropertyName) {
          add(
            node,
            "scene_forbidden_api",
            `'${node.text}' is not available in deterministic scenes; use the kit (k.random, k.marker, k.between)`,
          );
        }
      }
    } else if (node.kind === ts.SyntaxKind.ImportKeyword) {
      add(node, "scene_import_rejected", "dynamic import is not allowed");
    } else if (ts.isMetaProperty(node)) {
      add(node, "scene_forbidden_api", "import.meta is not allowed in scenes");
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  // Contract check: exactly one default export, written as defineScene(...).
  const defaultExports = sf.statements.filter(
    (stmt) => stmt.kind === ts.SyntaxKind.ExportAssignment,
  );
  const exportAssignment =
    defaultExports.length === 1 ? (defaultExports[0] as ts.ExportAssignment) : null;
  if (sf.statements.some((stmt) => ts.isExportAssignment(stmt) && stmt.isExportEquals)) {
    add(sf, "scene_contract_error", "use 'export default defineScene(...)', not 'export ='");
  } else if (!exportAssignment) {
    add(
      sf,
      "scene_contract_error",
      "scene.ts must have 'export default defineScene((k) => { ...; return (t) => ... })'",
    );
  } else if (
    !ts.isCallExpression(exportAssignment.expression) ||
    !ts.isIdentifier(exportAssignment.expression.expression) ||
    exportAssignment.expression.expression.text !== "defineScene"
  ) {
    add(
      exportAssignment.expression,
      "scene_contract_error",
      "default export must be defineScene((k) => { ...; return (t_ms) => { ... } })",
    );
  }
  return errors;
}

const PRELUDE = `
import type { SceneKit, SceneDefinition } from "@studio/kit";
declare global {
  const defineScene: (build: (k: SceneKit) => (t: number) => void) => SceneDefinition;
}
export {};
`;

function typecheck(source: string, jobKey: string): SceneCompileError[] {
  const virtualDir = path.join(RENDERER_ROOT, ".compile-virtual");
  const sceneFile = path.join(virtualDir, `${jobKey}-scene.ts`);
  const preludeFile = path.join(virtualDir, "studio-globals.d.ts");
  const options: ts.CompilerOptions = {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler,
    lib: ["lib.es2022.d.ts", "lib.dom.d.ts", "lib.dom.iterable.d.ts"],
    strict: true,
    noEmit: true,
    skipLibCheck: true,
    types: [],
    baseUrl: RENDERER_ROOT,
    paths: {
      "@studio/kit": ["src/kit/index.ts"],
    },
  };
  const host = ts.createCompilerHost(options, true);
  const originalFileExists = host.fileExists.bind(host);
  const originalReadFile = host.readFile.bind(host);
  const originalGetSourceFile = host.getSourceFile.bind(host);
  host.fileExists = (fileName: string): boolean => {
    if (fileName === sceneFile || fileName === preludeFile) return true;
    return originalFileExists(fileName);
  };
  host.readFile = (fileName: string): string | undefined => {
    if (fileName === sceneFile) return source;
    if (fileName === preludeFile) return PRELUDE;
    return originalReadFile(fileName);
  };
  host.getSourceFile = (
    fileName: string,
    languageVersion: ts.ScriptTarget,
    onError?: (message: string) => void,
    shouldCreateNewSourceFile?: boolean,
  ): ts.SourceFile | undefined => {
    if (fileName === sceneFile) {
      return ts.createSourceFile(fileName, source, languageVersion, true, ts.ScriptKind.TS);
    }
    if (fileName === preludeFile) {
      return ts.createSourceFile(fileName, PRELUDE, languageVersion, true, ts.ScriptKind.TS);
    }
    return originalGetSourceFile(fileName, languageVersion, onError, shouldCreateNewSourceFile);
  };
  const program = ts.createProgram([preludeFile, sceneFile], options, host);
  const sceneSource = program.getSourceFile(sceneFile);
  if (!sceneSource)
    return [
      {
        code: "scene_type_error",
        message: "scene.ts failed to parse",
        line: 1,
        column: 1,
        scene_line: "scene.ts:1:1",
      },
    ];
  const diagnostics = [
    ...program.getSyntacticDiagnostics(sceneSource),
    ...program.getSemanticDiagnostics(sceneSource),
  ];
  const errors: SceneCompileError[] = [];
  for (const diag of diagnostics) {
    if (diag.file && diag.file.fileName !== sceneFile) continue;
    const start = diag.start ?? 0;
    const { line, character } = ts.getLineAndCharacterOfPosition(sceneSource, start);
    const message = ts.flattenDiagnosticMessageText(diag.messageText, " ");
    errors.push({
      code: "scene_type_error",
      message: `scene.ts:${line + 1}:${character + 1}: error TS${diag.code}: ${message}`,
      line: line + 1,
      column: character + 1,
      scene_line: `scene.ts:${line + 1}:${character + 1}`,
    });
  }
  return errors;
}

export function compileScene(source: string, jobId: string): SceneCompileResult {
  if (!fs.existsSync(path.join(RENDERER_ROOT, "src/kit/index.ts"))) {
    return {
      ok: false,
      errors: [
        {
          code: "compile_runtime_missing",
          message:
            "renderer kit source is missing; the image must include renderer/src for scene type-checking",
          line: 1,
          column: 1,
          scene_line: "scene.ts:1:1",
        },
      ],
    };
  }
  const policyErrors = scanPolicy(source);
  if (policyErrors.length > 0) return { ok: false, errors: policyErrors };
  const checkErrors = typecheck(source, jobId.replace(/[^A-Za-z0-9._-]/g, "_"));
  if (checkErrors.length > 0) return { ok: false, errors: checkErrors };
  const output = ts.transpileModule(source, {
    fileName: "scene.ts",
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.ESNext,
      strict: false,
      sourceMap: false,
      removeComments: false,
    },
  });
  let js = output.outputText;
  js = js.replace(/from\s+["']three["']/g, 'from "/vendor/three.module.js"');
  js = js.replace(/from\s+["']@studio\/kit["']/g, 'from "/kit/index.js"');
  js = js.replace(/import\s+["']three["']/g, 'import "/vendor/three.module.js"');
  js = js.replace(/import\s+["']@studio\/kit["']/g, 'import "/kit/index.js"');
  return { ok: true, js: `${js}\n//# sourceURL=/scene/scene.ts\n`, errors: [] };
}
