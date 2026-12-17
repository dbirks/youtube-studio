/**
 * The contract check (task point 8): compares the real JSON of every typed
 * GET endpoint with the client types, at runtime, against the real server
 * (e2e/real.spec.ts). It catches fields the server omits or names
 * differently, and nulls where the type demands a value — the class of bug
 * behind the "undefined · 0:31" evidence chip and the black video player
 * (usage review 2026-12).
 *
 * The types are parsed from source with the TypeScript compiler API, so a
 * field added to src/api/types.ts is checked automatically. Endpoints whose
 * response type is not one of these files (settings sections, publishing,
 * voices, research, capture, SSE events, media bytes) have nothing to
 * compare against and are out of scope; the guidance types live in
 * src/screens/settings/types.ts and are checked too, because the guidance
 * evidence fields are exactly what broke (point 1).
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as ts from 'typescript';

/* ---------- the shape language ---------- */

export type Shape =
  | { kind: 'string' }
  | { kind: 'number' }
  | { kind: 'boolean' }
  | { kind: 'null' }
  | { kind: 'numberLiteral'; value: number }
  | { kind: 'enum'; values: string[] }
  | { kind: 'array'; item: Shape }
  | { kind: 'record'; value: Shape }
  | { kind: 'object'; fields: Field[] }
  | { kind: 'union'; shapes: Shape[] }
  | { kind: 'any' };

export interface Field {
  name: string;
  shape: Shape;
  optional: boolean;
}

interface TypesFile {
  interfaces: Map<string, { parents: string[]; members: ts.PropertySignature[] }>;
  aliases: Map<string, ts.TypeNode>;
}

/* ---------- parsing the type files ---------- */

const HERE = fileURLToPath(new URL('.', import.meta.url));

export function parseTypesFile(path: string): TypesFile {
  const source = readFileSync(path, 'utf8');
  const ast = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true);
  const interfaces = new Map<string, { parents: string[]; members: ts.PropertySignature[] }>();
  const aliases = new Map<string, ts.TypeNode>();
  for (const statement of ast.statements) {
    if (ts.isInterfaceDeclaration(statement)) {
      const parents: string[] = [];
      for (const clause of statement.heritageClauses ?? []) {
        for (const type of clause.types) parents.push(type.expression.getText());
      }
      interfaces.set(statement.name.text, {
        parents,
        members: statement.members.filter(ts.isPropertySignature),
      });
    } else if (ts.isTypeAliasDeclaration(statement)) {
      aliases.set(statement.name.text, statement.type);
    }
  }
  return { interfaces, aliases };
}

/* ---------- resolving a type node to a Shape ---------- */

const MAX_DEPTH = 12;

function shapeForName(name: string, file: TypesFile, depth: number): Shape {
  if (depth > MAX_DEPTH) return { kind: 'any' };
  const iface = file.interfaces.get(name);
  if (iface !== undefined) {
    const fields: Field[] = [];
    for (const parent of iface.parents) {
      const parentShape = shapeForName(parent, file, depth + 1);
      if (parentShape.kind === 'object') fields.push(...parentShape.fields);
    }
    for (const member of iface.members) {
      const memberName = member.name?.getText();
      if (memberName === undefined) continue;
      fields.push({
        name: memberName,
        shape: resolveType(member.type, file, depth + 1),
        optional: member.questionToken !== undefined,
      });
    }
    return { kind: 'object', fields };
  }
  const alias = file.aliases.get(name);
  if (alias !== undefined) return resolveType(alias, file, depth + 1);
  return { kind: 'any' };
}

function resolveType(node: ts.TypeNode | undefined, file: TypesFile, depth: number): Shape {
  if (node === undefined || depth > MAX_DEPTH) return { kind: 'any' };
  if (ts.isParenthesizedTypeNode(node)) return resolveType(node.type, file, depth + 1);
  switch (node.kind) {
    case ts.SyntaxKind.StringKeyword:
      return { kind: 'string' };
    case ts.SyntaxKind.NumberKeyword:
      return { kind: 'number' };
    case ts.SyntaxKind.BooleanKeyword:
      return { kind: 'boolean' };
    case ts.SyntaxKind.NullKeyword:
      return { kind: 'null' };
    case ts.SyntaxKind.UnknownKeyword:
    case ts.SyntaxKind.AnyKeyword:
      return { kind: 'any' };
    default:
      break;
  }
  if (ts.isStringLiteral(node)) return { kind: 'enum', values: [node.text] };
  if (ts.isNumericLiteral(node)) return { kind: 'numberLiteral', value: Number(node.text) };
  if (ts.isArrayTypeNode(node)) {
    return { kind: 'array', item: resolveType(node.elementType, file, depth + 1) };
  }
  if (ts.isUnionTypeNode(node)) {
    return { kind: 'union', shapes: node.types.map((t) => resolveType(t, file, depth + 1)) };
  }
  if (ts.isIntersectionTypeNode(node)) {
    /* Artifact = Record<string, unknown> & { id?: string }: the opaque half
       wins, the whole thing stays permissive. */
    return { kind: 'any' };
  }
  if (ts.isTypeReferenceNode(node)) {
    const name = node.typeName.getText();
    const args = node.typeArguments ?? [];
    if (name === 'Array' && args.length === 1) {
      return { kind: 'array', item: resolveType(args[0], file, depth + 1) };
    }
    if (name === 'Record' && args.length === 2) {
      const value = resolveType(args[1], file, depth + 1);
      return value.kind === 'any' ? { kind: 'any' } : { kind: 'record', value };
    }
    return shapeForName(name, file, depth + 1);
  }
  return { kind: 'any' };
}

/* ---------- checking a real value against a Shape ---------- */

const MAX_PROBLEMS = 60;

function kindName(shape: Shape): string {
  switch (shape.kind) {
    case 'string':
      return 'a string';
    case 'number':
      return 'a number';
    case 'boolean':
      return 'a boolean';
    case 'null':
      return 'null';
    case 'numberLiteral':
      return `the number ${String(shape.value)}`;
    case 'enum':
      return `one of ${shape.values.map((v) => JSON.stringify(v)).join(', ')}`;
    case 'array':
      return 'an array';
    case 'record':
      return 'an object';
    case 'object':
      return 'an object';
    case 'union':
      return 'one of the declared types';
    case 'any':
      return 'anything';
  }
}

function collect(
  shape: Shape,
  value: unknown,
  path: string,
  problems: string[],
  depth: number,
): void {
  if (problems.length >= MAX_PROBLEMS || depth > MAX_DEPTH) return;
  if (shape.kind === 'any') return;
  if (shape.kind === 'union') {
    const ok = shape.shapes.some((member) => {
      const sub: string[] = [];
      collect(member, value, path, sub, depth + 1);
      return sub.length === 0;
    });
    if (!ok) problems.push(`${path}: value does not match ${kindName(shape)}`);
    return;
  }
  if (value === null || value === undefined) {
    if (shape.kind !== 'null') {
      problems.push(`${path}: ${String(value)}, but the type says ${kindName(shape)}`);
    }
    return;
  }
  switch (shape.kind) {
    case 'string':
      if (typeof value !== 'string')
        problems.push(`${path}: ${kindName(shape)}, got ${typeof value}`);
      break;
    case 'number':
      if (typeof value !== 'number')
        problems.push(`${path}: ${kindName(shape)}, got ${typeof value}`);
      break;
    case 'boolean':
      if (typeof value !== 'boolean')
        problems.push(`${path}: ${kindName(shape)}, got ${typeof value}`);
      break;
    case 'numberLiteral':
      if (value !== shape.value) problems.push(`${path}: expected ${String(shape.value)}`);
      break;
    case 'enum':
      if (typeof value !== 'string' || !shape.values.includes(value)) {
        problems.push(`${path}: ${kindName(shape)}, got ${JSON.stringify(value)}`);
      }
      break;
    case 'array':
      if (!Array.isArray(value)) {
        problems.push(`${path}: ${kindName(shape)}, got ${typeof value}`);
        break;
      }
      for (const [index, item] of value.slice(0, 3).entries()) {
        collect(shape.item, item, `${path}[${String(index)}]`, problems, depth + 1);
      }
      break;
    case 'record':
      if (typeof value !== 'object' || Array.isArray(value)) {
        problems.push(`${path}: ${kindName(shape)}, got ${typeof value}`);
        break;
      }
      for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
        collect(shape.value, item, `${path}.${key}`, problems, depth + 1);
      }
      break;
    case 'object': {
      if (typeof value !== 'object' || Array.isArray(value)) {
        problems.push(`${path}: ${kindName(shape)}, got ${typeof value}`);
        break;
      }
      const record = value as Record<string, unknown>;
      for (const field of shape.fields) {
        const fieldPath = `${path}.${field.name}`;
        if (!(field.name in record)) {
          if (!field.optional) {
            problems.push(`${fieldPath}: missing — the server omits it or names it differently`);
          }
          continue;
        }
        collect(field.shape, record[field.name], fieldPath, problems, depth + 1);
      }
      break;
    }
    case 'null':
      break;
  }
}

/* ---------- the endpoints and the run ---------- */

async function getJson(baseUrl: string, path: string): Promise<unknown> {
  const response = await fetch(`${baseUrl}${path}`);
  if (!response.ok) throw new Error(`${path}: HTTP ${String(response.status)}`);
  return response.json();
}

/**
 * Runs the check against a real server and returns every mismatch. An empty
 * list means the real JSON matches the client types.
 */
export async function runContractCheck(baseUrl: string): Promise<string[]> {
  const problems: string[] = [];
  const api = parseTypesFile(resolve(HERE, '../src/api/types.ts'));
  const settings = parseTypesFile(resolve(HERE, '../src/screens/settings/types.ts'));
  const files = { api, settings };

  const projects = (await getJson(baseUrl, '/api/projects')) as { id: string; slug: string }[];
  const kv = projects.find((project) => project.slug === 'sample-kv-cache-growth') ?? projects[0];
  if (kv === undefined) return ['/api/projects: no projects to check against'];
  const detail = (await getJson(baseUrl, `/api/projects/${kv.id}`)) as {
    candidates: { revisions: { id: string; state: string }[] }[];
  };
  const readyRevision = detail.candidates
    .flatMap((candidate) => candidate.revisions)
    .find((revision) => revision.state === 'ready');
  const revisionId = readyRevision?.id ?? '';

  const endpoints: { path: string; typeName: string; which: 'api' | 'settings' }[] = [
    { path: '/api/shell', typeName: 'ShellResponse', which: 'api' },
    { path: '/api/home', typeName: 'HomeResponse', which: 'api' },
    { path: '/api/messages', typeName: 'MessagesResponse', which: 'api' },
    { path: '/api/projects', typeName: 'Project', which: 'api' },
    { path: `/api/projects/${kv.id}`, typeName: 'ProjectResponse', which: 'api' },
    { path: `/api/revisions/${revisionId}`, typeName: 'Revision', which: 'api' },
    { path: `/api/revisions/${revisionId}/narration`, typeName: 'Narration', which: 'api' },
    { path: '/api/library', typeName: 'LibraryResponse', which: 'api' },
    { path: '/api/guidance', typeName: 'GuidanceResponse', which: 'settings' },
  ];

  for (const endpoint of endpoints) {
    const file = files[endpoint.which];
    let root: Shape;
    if (endpoint.path === '/api/projects') {
      /* GET /api/projects is a list (contract: list[ProjectOut]). */
      root = { kind: 'array', item: shapeForName(endpoint.typeName, file, 0) };
    } else {
      root = shapeForName(endpoint.typeName, file, 0);
    }
    try {
      const json = await getJson(baseUrl, endpoint.path);
      collect(root, json, endpoint.path, problems, 0);
    } catch (error) {
      problems.push(`${endpoint.path}: ${String(error)}`);
    }
  }
  return problems;
}
