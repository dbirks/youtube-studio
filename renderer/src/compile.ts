// Scene type-checking and policy enforcement before any sandboxed execution.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as ts from "typescript";

const RENDERER_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ALLOWED_IMPORTS = new Set(["three", "@studio/kit"]);
/**
 * `import type { Vec3 } from "../../shared/types.js"` and friends: a type-only import of the
 * kit's own types, wherever the writer thinks they live. It is erased before the scene runs, so
 * treating it as "@studio/kit" adds no runtime module; the import check itself stays strict.
 */
const SHARED_TYPES_PATH = /(^|\/|\\)shared\/types(\.js)?$/;
function isSharedTypesImport(name: string): boolean {
  return SHARED_TYPES_PATH.test(name);
}
/** True when an import declaration imports types only (`import type ...` or every binding `type`-marked). */
function isTypeOnlyImport(node: ts.ImportDeclaration): boolean {
  const clause = node.importClause;
  if (!clause) return false;
  if (clause.isTypeOnly) return true;
  const bindings = clause.namedBindings;
  if (!bindings || !ts.isNamedImports(bindings)) return false;
  return bindings.elements.length > 0 && bindings.elements.every((element) => element.isTypeOnly);
}
/**
 * Diagnostic codes that are style, not mistakes, and must not fail a scene: the implicit-any
 * family (7005..7053) and unused-name family (6133..6205). A model writing a scene in one pass
 * leaves `const tokens = []`, unannotated parameters and the occasional unused import; none of
 * those are wrong-program signals. Wrong argument types, unknown names and bad arithmetic still
 * carry their own codes and still fail.
 */
const IMPLICIT_ANY_CODES = new Set([
  7005, 7006, 7008, 7010, 7011, 7015, 7016, 7019, 7022, 7023, 7024, 7029, 7031, 7034, 7051, 7052,
  7053,
]);
const UNUSED_NAME_CODES = new Set([6133, 6138, 6192, 6196, 6198, 6199, 6203, 6204, 6205]);
function isStyleDiagnostic(code: number, message: string): boolean {
  if (IMPLICIT_ANY_CODES.has(code) || UNUSED_NAME_CODES.has(code)) return true;
  // Backstop: any diagnostic TypeScript phrases as "implicitly has ... any" is implicit-any.
  return /implicitly has[\s\S]*\bany\b/.test(message);
}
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
          const typeOnlySharedTypes =
            ts.isImportDeclaration(node) && isSharedTypesImport(name) && isTypeOnlyImport(node);
          if (!typeOnlySharedTypes) {
            add(
              spec,
              "scene_import_rejected",
              `imports are limited to 'three' and '@studio/kit' (found '${name}')`,
            );
          }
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

/**
 * Point type-only imports of the kit's own shared types at "@studio/kit", which the type check
 * resolves and which re-exports every one of them. Only the specifier text is replaced, so the
 * line and column of everything before it (the imported names) are unchanged.
 */
function pointSharedTypesAtKit(source: string): string {
  const sf = ts.createSourceFile(
    "scene.ts",
    source,
    ts.ScriptTarget.ES2022,
    true,
    ts.ScriptKind.TS,
  );
  const ranges: Array<[start: number, end: number]> = [];
  const visit = (node: ts.Node): void => {
    if (
      ts.isImportDeclaration(node) &&
      node.moduleSpecifier &&
      ts.isStringLiteralLike(node.moduleSpecifier) &&
      !ALLOWED_IMPORTS.has(node.moduleSpecifier.text) &&
      isSharedTypesImport(node.moduleSpecifier.text) &&
      isTypeOnlyImport(node)
    ) {
      ranges.push([node.moduleSpecifier.getStart(sf), node.moduleSpecifier.getEnd()]);
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  if (ranges.length === 0) return source;
  let out = "";
  let last = 0;
  for (const [start, end] of ranges) {
    out += `${source.slice(last, start)}"@studio/kit"`;
    last = end;
  }
  out += source.slice(last);
  return out;
}

function typecheck(source: string, jobKey: string): SceneCompileError[] {
  const sceneSourceText = pointSharedTypesAtKit(source);
  const virtualDir = path.join(RENDERER_ROOT, ".compile-virtual");
  const sceneFile = path.join(virtualDir, `${jobKey}-scene.ts`);
  const preludeFile = path.join(virtualDir, "studio-globals.d.ts");
  const options: ts.CompilerOptions = {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler,
    lib: ["lib.es2022.d.ts", "lib.dom.d.ts", "lib.dom.iterable.d.ts"],
    strict: true,
    // noImplicitAny stays ON so `const tokens = []` evolves into a real array type instead of
    // collapsing to `never[]`. The implicit-any and unused-name diagnostics it reports are style,
    // not mistakes, and are dropped below; wrong argument types and unknown names still fail.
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
    if (fileName === sceneFile) return sceneSourceText;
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
      return ts.createSourceFile(
        fileName,
        sceneSourceText,
        languageVersion,
        true,
        ts.ScriptKind.TS,
      );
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
    const message = ts.flattenDiagnosticMessageText(diag.messageText, " ");
    // Style, not mistakes: implicit-any (a one-pass scene leaves `const tokens = []` or an
    // unannotated parameter) and unused names. Everything else still fails the check.
    if (isStyleDiagnostic(diag.code, message)) continue;
    const start = diag.start ?? 0;
    const { line, character } = ts.getLineAndCharacterOfPosition(sceneSource, start);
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
