import { readdirSync, readFileSync } from "node:fs";
import ts from "typescript";
import { describe, expect, it } from "vitest";

/**
 * Architecture boundaries between chat-core and its clients that ESLint and
 * dependency-cruiser cannot express.
 *
 * Rules shared by the web and native clients have exactly one
 * implementation in chat-core. Clients import them; a client function,
 * method or function-valued property named like a chat-core export is a
 * second copy of that rule.
 *
 * Clients import chat-core from its own module paths. ESLint bans every
 * re-export statement, export list, `export default name` and destructured
 * export of an object; an exported alias (`export const name = coreName`,
 * `= core.name` of a namespace import, an object, array or class that holds
 * them, or a module-level alias of them) would still hide the owner behind
 * a client-local path, so this test bans those too, and the ESLint-banned
 * forms in case that ban moves. A call's result is the callee's value, not
 * an alias (`makeApi(coreName)`).
 *
 * The sources are read with the TypeScript parser (a `.vue` file's
 * `<script>` blocks), so layout, comments and names do not matter.
 *
 * Browser globals, Hermes syntax and framework imports in chat-core are
 * ESLint (`packageConfigs` runtime "logic") and dependency-cruiser rules.
 */
const REPO = new URL("../../../../", import.meta.url);
const CORE_SOURCES = new URL("packages/chat-core/src/", REPO);
const CLIENT_SOURCES = ["webapp/src/", "mobile/src/", "packages/client/src/"];

const CORE_MODULE = /^@opencuria\/chat-core(?:\/|$)/;
const SCRIPT_BLOCK = /<script\b([^>]*)>([\s\S]*?)<\/script>/g;

/** A source's TypeScript: a `.vue` file's `<script>` blocks, other files whole. */
function parse(path: string, text: string): ts.SourceFile[] {
  const scripts = path.endsWith(".vue")
    ? [...text.matchAll(SCRIPT_BLOCK)].map((match) => ({
        tsx: /\blang=["']tsx["']/.test(match[1] ?? ""),
        text: match[2] ?? "",
      }))
    : [{ tsx: path.endsWith(".tsx"), text }];
  return scripts.map((script) =>
    ts.createSourceFile(
      path,
      script.text,
      {
        languageVersion: ts.ScriptTarget.Latest,
        jsDocParsingMode: ts.JSDocParsingMode.ParseNone,
      },
      false,
      script.tsx ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
    ),
  );
}

function hasModifier(node: ts.Node, kind: ts.SyntaxKind): boolean {
  return (
    ts.canHaveModifiers(node) &&
    (ts.getModifiers(node) ?? []).some((modifier) => modifier.kind === kind)
  );
}

function isExported(node: ts.Node): boolean {
  return hasModifier(node, ts.SyntaxKind.ExportKeyword);
}

type Wrapper =
  | ts.ParenthesizedExpression
  | ts.AsExpression
  | ts.SatisfiesExpression
  | ts.NonNullExpression
  | ts.TypeAssertion
  | ts.AwaitExpression;

function isWrapper(node: ts.Expression): node is Wrapper {
  return (
    ts.isParenthesizedExpression(node) ||
    ts.isAsExpression(node) ||
    ts.isSatisfiesExpression(node) ||
    ts.isNonNullExpression(node) ||
    ts.isTypeAssertionExpression(node) ||
    ts.isAwaitExpression(node)
  );
}

/** The expression without parentheses, assertions, `satisfies` and `await`. */
function unwrap(node: ts.Expression): ts.Expression {
  return isWrapper(node) ? unwrap(node.expression) : node;
}

/** Operators whose value is one of their operands. */
const EITHER_OPERAND = new Set<ts.SyntaxKind>([
  ts.SyntaxKind.AmpersandAmpersandToken,
  ts.SyntaxKind.BarBarToken,
  ts.SyntaxKind.QuestionQuestionToken,
]);
/** Operators whose value is their right operand. */
const RIGHT_OPERAND = new Set<ts.SyntaxKind>([
  ts.SyntaxKind.CommaToken,
  ts.SyntaxKind.EqualsToken,
]);

/**
 * The expressions a value may come from: both branches of `?:`, both
 * operands of `&&`, `||` and `??`, the right operand of `,` and `=`.
 */
function valueSources(node: ts.Expression): ts.Expression[] {
  const value = unwrap(node);
  if (ts.isConditionalExpression(value)) {
    return [...valueSources(value.whenTrue), ...valueSources(value.whenFalse)];
  }
  if (!ts.isBinaryExpression(value)) return [value];
  const operator = value.operatorToken.kind;
  if (EITHER_OPERAND.has(operator)) {
    return [...valueSources(value.left), ...valueSources(value.right)];
  }
  return RIGHT_OPERAND.has(operator) ? valueSources(value.right) : [value];
}

function isFunctionValue(node: ts.Expression): boolean {
  return valueSources(node).some(
    (value) => ts.isArrowFunction(value) || ts.isFunctionExpression(value),
  );
}

/** The names a binding declares (`a`, `{ a, b: c }`, `[a, ...rest]`). */
function boundNames(name: ts.BindingName): string[] {
  if (ts.isIdentifier(name)) return [name.text];
  const elements: readonly ts.ArrayBindingElement[] = name.elements;
  return elements.flatMap((element) =>
    ts.isBindingElement(element) ? boundNames(element.name) : [],
  );
}

function entityRoot(name: ts.EntityName): string {
  return ts.isIdentifier(name) ? name.text : entityRoot(name.left);
}

/** The module path of a chat-core module specifier. */
function coreModule(node: ts.Node | undefined): string | undefined {
  return node !== undefined &&
    ts.isStringLiteralLike(node) &&
    CORE_MODULE.test(node.text)
    ? node.text
    : undefined;
}

/** Chat-core binding names: local name -> the chat-core import it reads. */
type Bindings = ReadonlyMap<string, string>;

/**
 * The chat-core import a value reads without a call (`a`, `core.a`,
 * `core["a"]`) or the chat-core module it loads (`import("...")`,
 * `require("...")`).
 */
function coreRoot(node: ts.Expression, bindings: Bindings): string | undefined {
  const value = unwrap(node);
  if (
    ts.isPropertyAccessExpression(value) ||
    ts.isElementAccessExpression(value)
  ) {
    return coreRoot(value.expression, bindings);
  }
  if (ts.isIdentifier(value)) return bindings.get(value.text);
  if (!ts.isCallExpression(value)) return undefined;
  const loads =
    value.expression.kind === ts.SyntaxKind.ImportKeyword ||
    (ts.isIdentifier(value.expression) && value.expression.text === "require");
  return loads ? coreModule(value.arguments[0]) : undefined;
}

/**
 * The chat-core imports a value exposes: read directly, or held by an
 * object, array or class it builds. Methods and accessors run code.
 */
function exposed(node: ts.Expression, bindings: Bindings): string[] {
  return valueSources(node).flatMap((value) => {
    if (ts.isObjectLiteralExpression(value)) {
      return value.properties.flatMap((property) =>
        propertyExposed(property, bindings),
      );
    }
    if (ts.isArrayLiteralExpression(value)) {
      return value.elements.flatMap((element) =>
        exposed(
          ts.isSpreadElement(element) ? element.expression : element,
          bindings,
        ),
      );
    }
    if (ts.isClassExpression(value)) return classExposed(value, bindings);
    const root = coreRoot(value, bindings);
    return root === undefined ? [] : [root];
  });
}

function propertyExposed(
  property: ts.ObjectLiteralElementLike,
  bindings: Bindings,
): string[] {
  if (ts.isPropertyAssignment(property)) {
    return exposed(property.initializer, bindings);
  }
  if (ts.isShorthandPropertyAssignment(property)) {
    return exposed(property.name, bindings);
  }
  return ts.isSpreadAssignment(property)
    ? exposed(property.expression, bindings)
    : [];
}

/** What a class holds in its (static or instance) property initializers. */
function classExposed(
  node: ts.ClassLikeDeclaration,
  bindings: Bindings,
): string[] {
  return node.members.flatMap((member) =>
    ts.isPropertyDeclaration(member) && member.initializer !== undefined
      ? exposed(member.initializer, bindings)
      : [],
  );
}

/** `import name = require("@opencuria/chat-core/...")`: the name. */
function requiredName(statement: ts.ImportEqualsDeclaration): string[] {
  const reference = statement.moduleReference;
  return ts.isExternalModuleReference(reference) &&
    coreModule(reference.expression) !== undefined
    ? [statement.name.text]
    : [];
}

/** Local names of a chat-core import (default, named, namespace, `= require`). */
function importedNames(statement: ts.Statement): string[] {
  if (ts.isImportEqualsDeclaration(statement)) {
    return requiredName(statement);
  }
  if (
    !ts.isImportDeclaration(statement) ||
    coreModule(statement.moduleSpecifier) === undefined
  ) {
    return [];
  }
  const clause = statement.importClause;
  const named = clause?.namedBindings;
  const names = clause?.name === undefined ? [] : [clause.name.text];
  if (named === undefined) return names;
  return ts.isNamespaceImport(named)
    ? [...names, named.name.text]
    : [...names, ...named.elements.map((element) => element.name.text)];
}

/** Binds the names a module-level declaration aliases a chat-core import to. */
function bindAliases(
  declarator: ts.VariableDeclaration,
  bindings: Map<string, string>,
): void {
  const [root] =
    declarator.initializer === undefined
      ? []
      : exposed(declarator.initializer, bindings);
  if (root === undefined) return;
  for (const name of boundNames(declarator.name)) {
    if (!bindings.has(name)) bindings.set(name, root);
  }
}

/** A module's chat-core imports and the module-level names that alias them. */
function coreBindings(files: readonly ts.SourceFile[]): Bindings {
  const statements = files.flatMap((file) => [...file.statements]);
  const bindings = new Map(
    statements.flatMap(importedNames).map((name) => [name, name]),
  );
  const declarators = statements.flatMap((statement) =>
    ts.isVariableStatement(statement)
      ? [...statement.declarationList.declarations]
      : [],
  );
  let known = -1;
  while (known !== bindings.size) {
    known = bindings.size;
    for (const declarator of declarators) bindAliases(declarator, bindings);
  }
  return bindings;
}

/** An exported name and the chat-core import (or module) it aliases. */
type Alias = readonly [exported: string, root: string];

function variableAliases(statement: ts.Statement, bindings: Bindings): Alias[] {
  if (!ts.isVariableStatement(statement)) return [];
  return statement.declarationList.declarations.flatMap((declarator) => {
    const roots =
      declarator.initializer === undefined
        ? []
        : exposed(declarator.initializer, bindings);
    const names = boundNames(declarator.name);
    return roots.flatMap((root) => names.map((name): Alias => [name, root]));
  });
}

function classAliases(statement: ts.Statement, bindings: Bindings): Alias[] {
  if (!ts.isClassDeclaration(statement)) return [];
  const name = statement.name?.text ?? "default";
  return classExposed(statement, bindings).map((root): Alias => [name, root]);
}

/** `type U = T`, `type U = core.T` (type arguments make a new type). */
function typeAliasRoot(
  type: ts.TypeNode,
  bindings: Bindings,
): string | undefined {
  if (ts.isParenthesizedTypeNode(type))
    return typeAliasRoot(type.type, bindings);
  return ts.isTypeReferenceNode(type) && type.typeArguments === undefined
    ? bindings.get(entityRoot(type.typeName))
    : undefined;
}

function typeAliases(statement: ts.Statement, bindings: Bindings): Alias[] {
  if (!ts.isTypeAliasDeclaration(statement)) return [];
  const root = typeAliasRoot(statement.type, bindings);
  return root === undefined ? [] : [[statement.name.text, root]];
}

/** `export import name = core.name` and `export import name = require(...)`. */
function importEqualsAliases(
  statement: ts.Statement,
  bindings: Bindings,
): Alias[] {
  if (!ts.isImportEqualsDeclaration(statement)) return [];
  const reference = statement.moduleReference;
  const root = ts.isExternalModuleReference(reference)
    ? coreModule(reference.expression)
    : bindings.get(entityRoot(reference));
  return root === undefined ? [] : [[statement.name.text, root]];
}

/** `export namespace N { export const a = core.a }`; ambient blocks hold no values. */
function namespaceAliases(
  statement: ts.Statement,
  bindings: Bindings,
): Alias[] {
  if (!ts.isModuleDeclaration(statement)) return [];
  const body = statement.body;
  if (
    hasModifier(statement, ts.SyntaxKind.DeclareKeyword) ||
    body === undefined ||
    !ts.isModuleBlock(body)
  ) {
    return [];
  }
  const prefix = statement.name.text;
  return body.statements
    .flatMap((inner) => statementAliases(inner, bindings))
    .map(([name, root]): Alias => [`${prefix}.${name}`, root]);
}

const DECLARATION_ALIASES = [
  variableAliases,
  classAliases,
  typeAliases,
  importEqualsAliases,
  namespaceAliases,
];

/** `export { a as b }` of a chat-core import or an alias of one. */
function localExportAliases(
  node: ts.ExportDeclaration,
  bindings: Bindings,
): Alias[] {
  const clause = node.exportClause;
  if (clause === undefined || !ts.isNamedExports(clause)) return [];
  return clause.elements.flatMap((element): Alias[] => {
    const root = bindings.get((element.propertyName ?? element.name).text);
    return root === undefined ? [] : [[element.name.text, root]];
  });
}

/** `export ... from "@opencuria/chat-core/..."` in every form. */
function reExportAliases(node: ts.ExportDeclaration): Alias[] {
  const module = coreModule(node.moduleSpecifier);
  const clause = node.exportClause;
  if (module === undefined) return [];
  if (clause === undefined) return [["*", module]];
  if (ts.isNamespaceExport(clause)) return [[clause.name.text, module]];
  return clause.elements.map(
    (element): Alias => [
      element.name.text,
      (element.propertyName ?? element.name).text,
    ],
  );
}

/** The aliases a module-level statement exports, in every export form. */
function statementAliases(
  statement: ts.Statement,
  bindings: Bindings,
): Alias[] {
  if (ts.isExportAssignment(statement)) {
    const name = statement.isExportEquals === true ? "export=" : "default";
    return exposed(statement.expression, bindings).map(
      (root): Alias => [name, root],
    );
  }
  if (ts.isExportDeclaration(statement)) {
    return statement.moduleSpecifier === undefined
      ? localExportAliases(statement, bindings)
      : reExportAliases(statement);
  }
  return isExported(statement)
    ? DECLARATION_ALIASES.flatMap((aliases) => aliases(statement, bindings))
    : [];
}

/** Exported aliases of chat-core, as `<chat-core import> as <exported name>`. */
function aliasesOf(files: readonly ts.SourceFile[]): string[] {
  const bindings = coreBindings(files);
  const aliases = files.flatMap((file) =>
    file.statements.flatMap((statement) =>
      statementAliases(statement, bindings),
    ),
  );
  return [...new Set(aliases.map(([name, root]) => `${root} as ${name}`))];
}

function coreAliases(path: string, text: string): string[] {
  return aliasesOf(parse(path, text));
}

/** The name of a property, method or variable when it is static text. */
function staticName(
  name: ts.PropertyName | ts.BindingName,
): string | undefined {
  if (ts.isComputedPropertyName(name)) {
    const key = unwrap(name.expression);
    return ts.isStringLiteralLike(key) ? key.text : undefined;
  }
  if (ts.isPrivateIdentifier(name)) return name.text.slice(1);
  return ts.isObjectBindingPattern(name) || ts.isArrayBindingPattern(name)
    ? undefined
    : name.text;
}

/**
 * The function a node defines, by name: a function declaration or named
 * function expression, a method, or a function-valued variable or property.
 */
function definedFunction(node: ts.Node): string | undefined {
  if (ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node)) {
    return node.name?.text;
  }
  if (ts.isMethodDeclaration(node)) return staticName(node.name);
  const valued =
    ts.isVariableDeclaration(node) ||
    ts.isPropertyAssignment(node) ||
    ts.isPropertyDeclaration(node);
  return valued &&
    node.initializer !== undefined &&
    isFunctionValue(node.initializer)
    ? staticName(node.name)
    : undefined;
}

/** Every function a source defines (at any depth), by name. */
function functionsOf(files: readonly ts.SourceFile[]): string[] {
  const names: string[] = [];
  const visit = (node: ts.Node): void => {
    const name = definedFunction(node);
    if (name !== undefined) names.push(name);
    ts.forEachChild(node, visit);
  };
  for (const file of files) visit(file);
  return names;
}

function definedFunctions(path: string, text: string): string[] {
  return functionsOf(parse(path, text));
}

/** `export function name` and exported function-valued `const`s. */
function exportedFunction(statement: ts.Statement): string[] {
  if (ts.isFunctionDeclaration(statement)) {
    return statement.name === undefined ? [] : [statement.name.text];
  }
  if (!ts.isVariableStatement(statement)) return [];
  return statement.declarationList.declarations.flatMap((declarator) =>
    declarator.initializer !== undefined &&
    isFunctionValue(declarator.initializer)
      ? boundNames(declarator.name)
      : [],
  );
}

function sourceFiles(dir: URL): string[] {
  return readdirSync(dir, { recursive: true, encoding: "utf8" }).filter(
    (path) =>
      /\.(ts|tsx|vue)$/.test(path) &&
      !/\.test\.tsx?$/.test(path) &&
      !path.split(/[\\/]/).includes("node_modules"),
  );
}

let sharedNames: Set<string> | undefined;

/** chat-core's exported functions (read once). */
function sharedFunctions(): Set<string> {
  sharedNames ??= new Set(
    sourceFiles(CORE_SOURCES).flatMap((path) =>
      parse(path, readFileSync(new URL(path, CORE_SOURCES), "utf8")).flatMap(
        (file) => file.statements.filter(isExported).flatMap(exportedFunction),
      ),
    ),
  );
  return sharedNames;
}

/** A client source file (`webapp/src/...`), parsed once on first use. */
interface ClientSource {
  readonly path: string;
  /** Its directory, at most two levels below the client root. */
  readonly group: string;
  readonly text: string;
  files?: ts.SourceFile[];
}

const CLIENTS: readonly ClientSource[] = CLIENT_SOURCES.flatMap((root) => {
  const dir = new URL(root, REPO);
  return sourceFiles(dir).map((path) => {
    const folders = path.split(/[\\/]/).slice(0, -1).slice(0, 2);
    return {
      path: `${root}${path}`,
      group: root + folders.map((folder) => `${folder}/`).join(""),
      text: readFileSync(new URL(path, dir), "utf8"),
    };
  });
});

/**
 * One test per group: parsing every client at once would outlast a test's
 * time budget under coverage instrumentation.
 */
const GROUPS = [...new Set(CLIENTS.map((source) => source.group))].sort();

function parsed(source: ClientSource): ts.SourceFile[] {
  source.files ??= parse(source.path, source.text);
  return source.files;
}

/** `finding(files)` of every client source in a group, prefixed with its path. */
function clientFindings(
  group: string,
  finding: (files: readonly ts.SourceFile[]) => string[],
): string[] {
  return CLIENTS.filter((source) => source.group === group).flatMap((source) =>
    finding(parsed(source)).map((entry) => `${source.path}: ${entry}`),
  );
}

/** Client functions named like a chat-core export. */
function copiedFunctions(files: readonly ts.SourceFile[]): string[] {
  const names = sharedFunctions();
  return functionsOf(files).filter((name) => names.has(name));
}

function aliases(source: string): string[] {
  return coreAliases("module.ts", source);
}

describe("client boundaries", () => {
  it("reads chat-core's functions and every client function form", () => {
    expect(sharedFunctions()).toContain("setMcpKind");
    expect(
      definedFunctions(
        "module.ts",
        "export const run: (value: string) => string = (value) => value\n" +
          "const other = async (count: number) => count\n" +
          "export const wrapped: (\n  value: string,\n) => string =\n" +
          "  (value) => value;\n" +
          "const generic = <T,>(value: T): T => value\n" +
          "export const named = function (value: string) {}\n" +
          "export function* steps() {}\n",
      ),
    ).toEqual(["run", "other", "wrapped", "generic", "named", "steps"]);
    expect(
      definedFunctions(
        "module.ts",
        "const rows = {\n  format(ms: number): string {\n    return String(ms);\n  },\n" +
          "  arrow: (ms: number) => ms,\n  'quoted': function () {},\n" +
          "  ['computed']() {},\n  value: 1,\n};\n" +
          "class Rows {\n  method(): void {}\n  static field = (ms: number) => ms;\n" +
          "  #own = function () {};\n  get total(): number {\n    return 1;\n  }\n}\n" +
          "const commented = /* rows */ (ms: number) => ms;\n" +
          "const $dollar = ((ms: number) => ms) as (ms: number) => number;\n" +
          "const made = makeFormatter();\n" +
          "const handler = function inner() {};\n",
      ),
    ).toEqual([
      "format",
      "arrow",
      "quoted",
      "computed",
      "method",
      "field",
      "own",
      "commented",
      "$dollar",
      "handler",
      "inner",
    ]);
    expect(
      definedFunctions(
        "Panel.vue",
        '<template>\n  <p @click="() => run()">{{ mode() }}</p>\n</template>\n\n' +
          '<script lang="ts">\nexport const mode = () => "x";\n</script>\n\n' +
          '<script setup lang="ts">\nfunction run(): void {}\n</script>\n',
      ),
    ).toEqual(["mode", "run"]);
  });

  it("reads every client source", () => {
    expect(GROUPS).toEqual(
      expect.arrayContaining([
        "webapp/src/components/chat/",
        "mobile/src/ui/",
        "mobile/src/settings/pages/",
        "packages/client/src/",
      ]),
    );
    expect(CLIENTS.map((source) => source.path)).toEqual(
      expect.arrayContaining([
        "webapp/src/App.vue",
        "mobile/src/components/messages/MessageRow.tsx",
        "packages/client/src/api.ts",
      ]),
    );
  });

  it.each(GROUPS)(
    "leaves every chat-core function to chat-core: %s",
    (group) => {
      expect(clientFindings(group, copiedFunctions)).toEqual([]);
    },
  );

  it("lets clients import chat-core directly instead of aliasing it", () => {
    expect(
      aliases("import { a } from '@opencuria/chat-core/x'\nexport const b = a"),
    ).toEqual(["a as b"]);
    expect(
      aliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "export const b: typeof a = a\nexport type U = T\n",
      ),
    ).toEqual(["a as b", "T as U"]);
    expect(
      aliases("import { a } from '@opencuria/chat-core/x'\nexport default a\n"),
    ).toEqual(["a as default"]);
    expect(
      aliases(
        "import * as core from '@opencuria/chat-core/x'\n" +
          "export const b = core.a\nexport type U = core.T\nexport default core.c;\n",
      ),
    ).toEqual(["core as b", "core as U", "core as default"]);
    expect(
      aliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "export const aLongNameForTheAlias: typeof a =\n  a;\n" +
          "export const b: (\n  value: number,\n) => string = a;\n" +
          "export type ALongNameForTheTypeAlias =\n  T;\n" +
          "export const c = a satisfies (value: number) => string;\n" +
          "export const d = a!\n",
      ),
    ).toEqual([
      "a as aLongNameForTheAlias",
      "a as b",
      "T as ALongNameForTheTypeAlias",
      "a as c",
      "a as d",
    ]);
    expect(
      aliases(
        "import * as core from '@opencuria/chat-core/x'\n" +
          "export const { a } = core\n" +
          "export const {\n  b: renamed,\n  c,\n} = core;\n" +
          "export const [first] = core.pairs\n",
      ),
    ).toEqual(["core as a", "core as renamed", "core as c", "core as first"]);
  });

  it("reads every layout and value form of an alias", () => {
    expect(
      aliases(
        "import { a, b } from '@opencuria/chat-core/x'\n" +
          "import * as $core from '@opencuria/chat-core/y'\n" +
          "export const c = a; // the rows' formatter\n" +
          "export const d = a,\n  e = b;\n" +
          "export const f = /* rows */ a;\n" +
          "export const $g = a;\n" +
          "export const h = $core.a;\n" +
          "export const i: {\n  run: typeof a;\n\n  count: number;\n} = { run: a, count: 1 };\n" +
          "export const { j } = { ...$core };\n" +
          "export const [k] = [$core.a];\n" +
          "export const { l } = { l: b };\n",
      ),
    ).toEqual([
      "a as c",
      "a as d",
      "b as e",
      "a as f",
      "a as $g",
      "$core as h",
      "a as i",
      "$core as j",
      "$core as k",
      "b as l",
    ]);
    expect(
      aliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "const local = a;\nconst table = { format: local };\n" +
          "export const m = table.format;\n" +
          "export const n = ready ? a : fallback;\n" +
          "export const o = (0, a);\n" +
          "export const p = (a as typeof a)!;\n" +
          "export const q = [...[a]];\n" +
          "export class R {\n  static format = a;\n}\n" +
          "export { local as s };\n" +
          "export { t } from '@opencuria/chat-core/z';\n" +
          "export * from '@opencuria/chat-core/z';\n" +
          "export * as u from '@opencuria/chat-core/z';\n" +
          "export const v = await import('@opencuria/chat-core/z');\n" +
          "export type W = (T);\n" +
          "export namespace N {\n  export const x = a;\n}\n",
      ),
    ).toEqual([
      "a as m",
      "a as n",
      "a as o",
      "a as p",
      "a as q",
      "a as R",
      "a as s",
      "t as t",
      "@opencuria/chat-core/z as *",
      "@opencuria/chat-core/z as u",
      "@opencuria/chat-core/z as v",
      "T as W",
      "a as N.x",
    ]);
    expect(
      coreAliases(
        "Panel.vue",
        '<script setup lang="ts">\nimport { a } from "@opencuria/chat-core/x";\n</script>\n\n' +
          '<script lang="ts">\nexport const b = a;\n</script>\n',
      ),
    ).toEqual(["a as b"]);
  });

  it("leaves calls, code and local names alone", () => {
    expect(
      aliases(
        "import { a, makeApi, type T } from '@opencuria/chat-core/x'\n" +
          "export const { list } = makeApi(a)\n" +
          "export const b: T =\n  a(1);\n" +
          "export type U = T<string>\n" +
          "declare module 'm' {\n  export const c: T\n}\n\nconst d = a\n" +
          "export const e = (value: number) => a(value);\n" +
          "export function f() {\n  return a;\n}\n" +
          "export const g = {\n  run(value: number) {\n    return a(value);\n  },\n};\n" +
          "export const h = new Map([[1, a]]);\n" +
          "export const i = { ...other, count: 1 };\n",
      ),
    ).toEqual([]);
  });

  it.each(GROUPS)("imports chat-core directly, never an alias: %s", (group) => {
    expect(clientFindings(group, aliasesOf)).toEqual([]);
  });
});
