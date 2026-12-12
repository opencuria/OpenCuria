import { readdirSync, readFileSync } from "node:fs";
import ts from "typescript";

/**
 * How clientBoundaries.test.ts reads chat-core and its clients (every source,
 * a `.vue` file's `<script>` blocks, with the TypeScript parser, so layout,
 * comments and names do not matter) and finds the functions a client
 * defines; clientAliases.fixtures.ts finds its aliases of chat-core.
 */
const REPO = new URL("../../../../", import.meta.url);
const CORE_SOURCES = new URL("packages/chat-core/src/", REPO);
/**
 * Every client source: folders, and the mobile entry and Expo Router routes
 * outside `mobile/src/` (routes only render a screen; a rule there would
 * still be a copy).
 */
const CLIENT_SOURCES = [
  "webapp/src/",
  "mobile/src/",
  "mobile/app/",
  "mobile/index.ts",
  "packages/client/src/",
];

const SCRIPT_BLOCK = /<script\b([^>]*)>([\s\S]*?)<\/script>/g;

/** A source's TypeScript: a `.vue` file's `<script>` blocks, other files whole. */
export function parse(path: string, text: string): ts.SourceFile[] {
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

export function hasModifier(node: ts.Node, kind: ts.SyntaxKind): boolean {
  return (
    ts.canHaveModifiers(node) &&
    (ts.getModifiers(node) ?? []).some((modifier) => modifier.kind === kind)
  );
}

export function isExported(node: ts.Node): boolean {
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
export function unwrap(node: ts.Expression): ts.Expression {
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
/** Operators that give their left side a value (`=`, `||=`, `&&=`, `??=`). */
export const ASSIGNMENTS = new Set<ts.SyntaxKind>([
  ts.SyntaxKind.EqualsToken,
  ts.SyntaxKind.BarBarEqualsToken,
  ts.SyntaxKind.AmpersandAmpersandEqualsToken,
  ts.SyntaxKind.QuestionQuestionEqualsToken,
]);

/**
 * The expressions a value may come from: both branches of `?:`, both
 * operands of `&&`, `||` and `??`, the right operand of `,` and `=`.
 */
export function valueSources(node: ts.Expression): ts.Expression[] {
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

export type MemberAccess =
  | ts.PropertyAccessExpression
  | ts.ElementAccessExpression;

export function isMemberAccess(node: ts.Expression): node is MemberAccess {
  return (
    ts.isPropertyAccessExpression(node) || ts.isElementAccessExpression(node)
  );
}

/** A member's static key: `a` of `.a` and `["a"]`, `0` of `[0]`. */
function memberKey(access: MemberAccess): string | undefined {
  if (ts.isPropertyAccessExpression(access)) return staticName(access.name);
  const key = unwrap(access.argumentExpression);
  return ts.isStringLiteralLike(key) || ts.isNumericLiteral(key)
    ? key.text
    : undefined;
}

/** What a literal holds under a key: a value or a method (which runs code). */
type LiteralPart = ts.Expression | ts.MethodDeclaration;

function propertyValue(
  property: ts.ObjectLiteralElementLike,
): LiteralPart | undefined {
  if (ts.isPropertyAssignment(property)) return property.initializer;
  if (ts.isShorthandPropertyAssignment(property)) return property.name;
  return ts.isMethodDeclaration(property) ? property : undefined;
}

/**
 * What an object or array literal holds under a static key (`{ a: x }` at
 * `a`, `[x]` at `0`); `undefined` when a spread, an accessor or a key that
 * is no static text leaves it open.
 */
function literalMember(
  literal: ts.Expression,
  key: string | undefined,
): LiteralPart | undefined {
  if (key === undefined) return undefined;
  if (ts.isArrayLiteralExpression(literal)) {
    const elements = literal.elements;
    return elements.some(ts.isSpreadElement)
      ? undefined
      : elements[Number(key)];
  }
  if (
    !ts.isObjectLiteralExpression(literal) ||
    literal.properties.some(ts.isSpreadAssignment)
  ) {
    return undefined;
  }
  const property = literal.properties
    .filter(
      (candidate) =>
        candidate.name !== undefined && staticName(candidate.name) === key,
    )
    .at(-1);
  return property === undefined ? undefined : propertyValue(property);
}

/** What a member of an object or array literal reads (`{ a: x }.a`, `[x][0]`). */
export function readLiteral(access: MemberAccess): LiteralPart | undefined {
  const base = unwrap(access.expression);
  return ts.isObjectLiteralExpression(base) || ts.isArrayLiteralExpression(base)
    ? literalMember(base, memberKey(access))
    : undefined;
}

/** `useCallback` of `useCallback(...)` and of `React.useCallback(...)`. */
function hookName(call: ts.CallExpression): string | undefined {
  const callee = unwrap(call.expression);
  if (ts.isIdentifier(callee)) return callee.text;
  return ts.isPropertyAccessExpression(callee) ? callee.name.text : undefined;
}

/**
 * Hooks hold the function they get first: React's `useCallback(fn, deps)`,
 * `useEffectEvent(fn)` and `useRef(fn)`, the apps' own
 * (`useLatestHandler(fn, absent)`) and VueUse's (`useDebounceFn(fn)`), so
 * every `use*` call does, and Vue's `ref(fn)` / `shallowRef(fn)` (templates
 * unwrap refs, so the name calls it). Factory hooks hold what their function
 * returns (`useMemo(() => fn, deps)`, `computed(() => fn)`).
 */
const HOOK = /^use[A-Z]/;
const FUNCTION_REFS = new Set(["ref", "shallowRef"]);
const FACTORY_HOOKS = new Set(["useMemo", "computed"]);

/** The values a function returns: an arrow's expression body or its `return`s. */
function returnedValues(node: ts.Expression): ts.Expression[] {
  const factory = unwrap(node);
  if (!ts.isArrowFunction(factory) && !ts.isFunctionExpression(factory)) {
    return [];
  }
  if (!ts.isBlock(factory.body)) return [factory.body];
  const values: ts.Expression[] = [];
  const visit = (child: ts.Node): void => {
    if (ts.isReturnStatement(child) && child.expression !== undefined) {
      values.push(child.expression);
    }
    if (!ts.isFunctionLike(child)) ts.forEachChild(child, visit);
  };
  ts.forEachChild(factory.body, visit);
  return values;
}

/**
 * A hook that holds a function (HOOK, FUNCTION_REFS, FACTORY_HOOKS). Other
 * calls, and hooks given or making a value, return what their callee makes
 * (`computed(() => rows)` holds rows, `makeFormatter(fn)` its result).
 */
function isFunctionHook(call: ts.CallExpression): boolean {
  const [argument] = call.arguments;
  const hook = hookName(call);
  if (argument === undefined || hook === undefined) return false;
  if (FACTORY_HOOKS.has(hook)) {
    return returnedValues(argument).some(isFunctionValue);
  }
  const holds = HOOK.test(hook) || FUNCTION_REFS.has(hook);
  return holds && isFunctionValue(argument);
}

function isFunctionPart(part: LiteralPart | undefined): boolean {
  if (part === undefined) return false;
  return ts.isMethodDeclaration(part) || isFunctionValue(part);
}

/**
 * A function value: a function or arrow expression, a hook's function or a
 * literal's function member (`{ f: () => 1 }.f`), behind any value source.
 */
function isFunctionValue(node: ts.Expression): boolean {
  return valueSources(node).some((value) => {
    if (ts.isArrowFunction(value) || ts.isFunctionExpression(value)) {
      return true;
    }
    if (ts.isCallExpression(value)) return isFunctionHook(value);
    return isMemberAccess(value) && isFunctionPart(readLiteral(value));
  });
}

/** The names a binding declares (`a`, `{ a, b: c }`, `[a, ...rest]`). */
export function boundNames(name: ts.BindingName): string[] {
  if (ts.isIdentifier(name)) return [name.text];
  const elements: readonly ts.ArrayBindingElement[] = name.elements;
  return elements.flatMap((element) =>
    ts.isBindingElement(element) ? boundNames(element.name) : [],
  );
}

/** A name a node gives a value, and that value. */
type Named = readonly [
  name: string | undefined,
  value: LiteralPart | undefined,
];

/**
 * The names a binding gives values; a pattern reads its literal by key or
 * position (`const [a] = [f]`, `const { k: a } = { k: f }`).
 */
function bound(
  name: ts.BindingName,
  value: ts.Expression | undefined,
): Named[] {
  if (ts.isIdentifier(name)) return [[name.text, value]];
  const literal = value === undefined ? undefined : unwrap(value);
  return name.elements.flatMap((element, index): Named[] => {
    if (!ts.isBindingElement(element) || literal === undefined) return [];
    const key = ts.isArrayBindingPattern(name)
      ? String(index)
      : staticName(element.propertyName ?? element.name);
    const part = literalMember(literal, key);
    return part !== undefined && ts.isMethodDeclaration(part)
      ? [[staticName(element.name), part]]
      : bound(element.name, part);
  });
}

/** The name an assignment writes: `name`, `object.name`, `object["name"]`. */
function targetName(node: ts.Expression): string | undefined {
  const target = unwrap(node);
  if (ts.isIdentifier(target)) return target.text;
  return isMemberAccess(target) ? memberKey(target) : undefined;
}

function jsxValue(attribute: ts.JsxAttribute): Named {
  const value = attribute.initializer;
  return [
    ts.isIdentifier(attribute.name) ? attribute.name.text : undefined,
    value !== undefined && ts.isJsxExpression(value)
      ? value.expression
      : undefined,
  ];
}

/**
 * The names a node gives values: a variable, parameter or destructured
 * default, a property or class field, a JSX attribute, an assignment.
 */
function namedValues(node: ts.Node): readonly Named[] {
  if (
    ts.isVariableDeclaration(node) ||
    ts.isParameter(node) ||
    ts.isBindingElement(node)
  ) {
    return bound(node.name, node.initializer);
  }
  if (ts.isPropertyAssignment(node) || ts.isPropertyDeclaration(node)) {
    return [[staticName(node.name), node.initializer]];
  }
  if (ts.isJsxAttribute(node)) return [jsxValue(node)];
  return ts.isBinaryExpression(node) && ASSIGNMENTS.has(node.operatorToken.kind)
    ? [[targetName(node.left), node.right]]
    : [];
}

/**
 * The functions a node defines, by name: a function declaration or named
 * function expression, a method, or a name given a function value.
 */
function definedFunction(node: ts.Node): string[] {
  if (ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node)) {
    return node.name === undefined ? [] : [node.name.text];
  }
  if (ts.isMethodDeclaration(node)) {
    const name = staticName(node.name);
    return name === undefined ? [] : [name];
  }
  return namedValues(node).flatMap(([name, value]) =>
    name !== undefined && isFunctionPart(value) ? [name] : [],
  );
}

/** Every function a source defines (at any depth), by name. */
function functionsOf(files: readonly ts.SourceFile[]): string[] {
  const names: string[] = [];
  const visit = (node: ts.Node): void => {
    names.push(...definedFunction(node));
    ts.forEachChild(node, visit);
  };
  for (const file of files) visit(file);
  return names;
}

export function definedFunctions(path: string, text: string): string[] {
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

/**
 * TypeScript (`.ts`, `.tsx`, `.mts`, `.cts`) and Vue sources other than
 * tests; declarations too (a declared function named like a chat-core export
 * points at a copy in JavaScript).
 */
export function isSource(path: string): boolean {
  return (
    /\.(?:[cm]?tsx?|vue)$/.test(path) &&
    !/\.test\.[cm]?tsx?$/.test(path) &&
    !path.split(/[\\/]/).includes("node_modules")
  );
}

function sourceFiles(dir: URL): string[] {
  return readdirSync(dir, { recursive: true, encoding: "utf8" }).filter(
    isSource,
  );
}

let sharedNames: Set<string> | undefined;

/** chat-core's exported functions (read once). */
export function sharedFunctions(): Set<string> {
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

export const CLIENTS: readonly ClientSource[] = CLIENT_SOURCES.flatMap(
  (root) => {
    if (!root.endsWith("/")) {
      const text = readFileSync(new URL(root, REPO), "utf8");
      return [{ path: root, group: root, text }];
    }
    const dir = new URL(root, REPO);
    return sourceFiles(dir).map((path) => {
      const folders = path.split(/[\\/]/).slice(0, -1).slice(0, 2);
      return {
        path: `${root}${path}`,
        group: root + folders.map((folder) => `${folder}/`).join(""),
        text: readFileSync(new URL(path, dir), "utf8"),
      };
    });
  },
);

/**
 * One test per group: parsing every client at once would outlast a test's
 * time budget under coverage instrumentation.
 */
export const GROUPS = [
  ...new Set(CLIENTS.map((source) => source.group)),
].sort();

function parsed(source: ClientSource): ts.SourceFile[] {
  source.files ??= parse(source.path, source.text);
  return source.files;
}

/** `finding(files)` of every client source in a group, prefixed with its path. */
export function clientFindings(
  group: string,
  finding: (files: readonly ts.SourceFile[]) => string[],
): string[] {
  return CLIENTS.filter((source) => source.group === group).flatMap((source) =>
    finding(parsed(source)).map((entry) => `${source.path}: ${entry}`),
  );
}

/** Client functions named like a chat-core export. */
export function copiedFunctions(files: readonly ts.SourceFile[]): string[] {
  const names = sharedFunctions();
  return functionsOf(files).filter((name) => names.has(name));
}
