/**
 * ESLint rule of every test file (eslint.shared.ts `testRules`): code that
 * runs while a test file is collected reads no environment.
 *
 * Which tests a file registers must not depend on where it runs. A table
 * filtered by an environment variable or the platform
 * (`it.each(ROWS.filter((row) => process.env[row] !== undefined))`,
 * `describe.each(Platform.OS === "ios" ? A : B)`) registers fewer tests in CI
 * than elsewhere, and no runner reports a test it never got.
 *
 * Collection runs a file's top level, its suite bodies, the callbacks they
 * call (tables, mock factories, `(() => ...)()`) and every function of the
 * file they use; test bodies and hooks run later. In that code the rule
 * reports `process`, `import.meta.env`, React Native's `Platform`,
 * `navigator`'s platform fields, `node:os`, `node:child_process`, the file
 * system's probes (`existsSync`, `stat`, `access`) and reads of absolute
 * paths, whether imported, required or loaded (`vi.importActual`,
 * `jest.requireActual`), reached through the global object
 * (`globalThis.process`, `document.defaultView.navigator`), held by another
 * name (`const browser = navigator`, `const { userAgent } = navigator`,
 * `const { existsSync } = fs`) or handed on (`isMac(navigator)`). A path is
 * absolute when it is written so, held by a variable, or built from one
 * (`join("/usr", name)`, `` `/etc/${name}` ``, `"/opt/" + name`,
 * `new URL("file:///...")`). Binding the file system or React Native (or a
 * function of it) reads nothing; using it does. Reading the repository's
 * files stays allowed: a table of committed files is the same everywhere,
 * and a missing file fails the file loudly. Writing the environment
 * (`process.env.X = ...`) and stubbing a navigator field
 * (`vi.spyOn(navigator, "userAgent", "get")`) are no reads; a name in a type
 * (`typeof navigator`) runs nothing.
 *
 * The rule reads one file: a function of another module that reads the
 * environment and runs while the file is collected is outside it (AGENTS.md
 * states the rule for reviews).
 */
import type { Rule, Scope, SourceCode } from "eslint";

type EsNode = NonNullable<Parameters<SourceCode["getText"]>[0]>;
type Node = Rule.Node;
type FunctionNode = Extract<
  Node,
  {
    type:
      | "FunctionDeclaration"
      | "FunctionExpression"
      | "ArrowFunctionExpression";
  }
>;
type CallNode = Extract<EsNode, { type: "CallExpression" }>;
/** A member read off a value: its name (null: not known) and the read. */
interface MemberRead {
  readonly name: string | null;
  readonly read: EsNode;
}
type PatternProperty = Extract<
  EsNode,
  { type: "ObjectPattern" }
>["properties"][number];

const MESSAGE =
  "Code that runs while a test file is collected (its top level, suite bodies, tables, mock factories and the functions they call) reads no environment: process, import.meta.env, Platform, navigator's platform fields, node:os, node:child_process, file probes (existsSync, stat, access) or reads of absolute paths, also through another name or the global object. The tests a file registers would depend on where it runs, and no runner reports a test it never got. Read it in a test or hook; a test that needs what CI lacks skips itself (context.skip(condition, note), runtimeSkips).";

/** Calls whose function runs after collection: a test's body, a hook. */
const TESTS = /^(it|test|bench)$/;
const HOOKS = /^(beforeAll|afterAll|beforeEach|afterEach)$/;
/** File system calls that probe what a machine has instead of reading a file. */
const FILE_PROBES = /^(exists|access|stat|lstat|statfs)(Sync)?$/;
const ABSOLUTE_PATH = /^(\/|~|[A-Za-z]:[\\/]|file:)/;
/** How far a path is followed through variables and the calls that build it. */
const PATH_DEPTH = 8;
/** Calls that load a module: `require`, `jest.requireActual`, `vi.importActual`. */
const LOADERS = /^(require|requireActual|requireMock|importActual|importMock)$/;
const NAVIGATOR_FIELDS =
  /^(platform|userAgent|userAgentData|hardwareConcurrency|language|languages|appVersion|oscpu|deviceMemory)$/;
/** Calls that stub or delete an object's member instead of reading it. */
const STUBS = /^(spyOn|replaceProperty|set|deleteProperty)$/;
/** Calls that write an object's members and hand it back (as a statement). */
const WRITES = /^(defineProperty|defineProperties|assign)$/;
/** Calls that read the member their second argument names (`Reflect.get(o, "x")`). */
const MEMBER_READS = /^(Reflect|Object)\.(get|getOwnPropertyDescriptor|has)$/;

/**
 * What a value is to the rule: reading a `read` value reads the environment,
 * so does reading `process` (writing it does not); the others hold members
 * that may (a module, the global object, `navigator`, `import.meta`), and a
 * file function reads the environment when it is called on an absolute
 * path. A module of `environment` loaded into a name gives that name `read`.
 */
type Kind =
  | "read"
  | "process"
  | "global"
  | "document"
  | "navigator"
  | "meta"
  | "environment"
  | "fileSystem"
  | "filePromises"
  | "fileFunction"
  | "reactNative";

const GLOBALS: ReadonlyMap<string, Kind> = new Map<string, Kind>([
  ["process", "process"],
  ["navigator", "navigator"],
  ["document", "document"],
  ["globalThis", "global"],
  ["global", "global"],
  ["window", "global"],
  ["self", "global"],
]);

const MODULE_KINDS: readonly (readonly [RegExp, Kind])[] = [
  [/^(node:)?process$/, "read"],
  [/^(node:)?(os|child_process)$/, "environment"],
  [/^(node:)?fs$/, "fileSystem"],
  [/^(node:)?fs\/promises$/, "filePromises"],
  [/^react-native$/, "reactNative"],
];

/** Modules: binding a member (`const { existsSync } = fs`) reads nothing, using it does. */
const MODULES: ReadonlySet<Kind> = new Set<Kind>([
  "environment",
  "fileSystem",
  "filePromises",
  "reactNative",
]);

function fileMember(name: string): Kind {
  return FILE_PROBES.test(name) ? "read" : "fileFunction";
}

/** What the member `name` of a `kind` value is; null: nothing of the environment. */
const MEMBERS: Readonly<Record<Kind, (name: string) => Kind | null>> = {
  read: () => "read",
  process: () => "read",
  global: (name) => GLOBALS.get(name) ?? null,
  document: (name) => (name === "defaultView" ? "global" : null),
  navigator: (name) => (NAVIGATOR_FIELDS.test(name) ? "read" : null),
  meta: (name) => (name === "env" ? "read" : null),
  environment: () => "read",
  fileSystem: (name) =>
    name === "promises" ? "filePromises" : fileMember(name),
  filePromises: fileMember,
  fileFunction: () => null,
  reactNative: (name) => (name === "Platform" ? "read" : null),
};

/** Nodes that hand a value on unchanged (`await x`, `x as T`, `x!`, `a ?? x`). */
const HANDS_ON = new Set<string>([
  "AwaitExpression",
  "ChainExpression",
  "LogicalExpression",
  "TSAsExpression",
  "TSNonNullExpression",
  "TSSatisfiesExpression",
  "TSTypeAssertion",
]);
/** TypeScript nodes that hold an expression unchanged. */
const TYPE_WRAPPERS = new Set<string>([
  "TSAsExpression",
  "TSNonNullExpression",
  "TSSatisfiesExpression",
  "TSTypeAssertion",
]);
/** Where a name is a type (`typeof navigator` in a type), not a value read. */
const TYPE_QUERY = new Set<string>(["TSTypeQuery", "TSQualifiedName"]);
/** Nodes a function value passes through on its way to a binding. */
const VALUE_HOLDERS = new Set<string>([
  "Property",
  "ObjectExpression",
  "ArrayExpression",
  "MethodDefinition",
  "PropertyDefinition",
  "ClassBody",
  "ClassExpression",
  "ConditionalExpression",
  "LogicalExpression",
  "SequenceExpression",
  "ChainExpression",
  "TSAsExpression",
  "TSSatisfiesExpression",
  "TSNonNullExpression",
]);

function node(value: EsNode): Node {
  return value as Node;
}

function parentOf(value: EsNode): Node | null {
  return value.type === "Program" ? null : node(value).parent;
}

function isNode(value: unknown): value is EsNode {
  return typeof value === "object" && value !== null && "type" in value;
}

function isFunction(value: EsNode): value is FunctionNode {
  return (
    value.type === "FunctionDeclaration" ||
    value.type === "FunctionExpression" ||
    value.type === "ArrowFunctionExpression"
  );
}

function enclosingFunction(value: EsNode): FunctionNode | null {
  for (let current = parentOf(value); current; current = parentOf(current))
    if (isFunction(current)) return current;
  return null;
}

function propertyName(member: EsNode): string | null {
  if (member.type !== "MemberExpression") return null;
  const { property } = member;
  if (property.type === "Identifier" && !member.computed) return property.name;
  return property.type === "Literal" && typeof property.value === "string"
    ? property.value
    : null;
}

/** `it` for `it(...)`, `it.each(rows)(...)` and ``it.each`table`(...)``. */
function rootName(call: EsNode): string | null {
  let current = call;
  for (;;) {
    if (current.type === "CallExpression") current = current.callee;
    else if (current.type === "MemberExpression") current = current.object;
    else if (current.type === "TaggedTemplateExpression") current = current.tag;
    else return current.type === "Identifier" ? current.name : null;
  }
}

/** Whether a call's function arguments run after collection. */
function defers(call: Node): boolean {
  const name = rootName(call) ?? "";
  if (call.type !== "CallExpression") return false;
  if (HOOKS.test(name)) return call.callee.type === "Identifier";
  const outermost = !(
    call.parent.type === "CallExpression" && call.parent.callee === call
  );
  return outermost && TESTS.test(name);
}

/** The outermost expression of a chain (`process.env.X` for `process`), through `await`. */
function chainTop(value: EsNode): EsNode {
  let top = value;
  for (let parent = parentOf(top); parent; parent = parentOf(top)) {
    const holds =
      (parent.type === "MemberExpression" && parent.object === top) ||
      parent.type === "AwaitExpression";
    if (!holds) break;
    top = parent;
  }
  return top;
}

/** Whether a chain from `value` (`process.env.X`) is the target of `=` or `delete`. */
function isWriteTarget(value: EsNode): boolean {
  const top = chainTop(value);
  const parent = parentOf(top);
  if (parent?.type === "UnaryExpression") return parent.operator === "delete";
  return (
    parent?.type === "AssignmentExpression" &&
    parent.operator === "=" &&
    parent.left === top
  );
}

/** The text of a string literal or a template literal without expressions. */
function stringValue(value: EsNode | undefined): string | null {
  if (value?.type === "Literal")
    return typeof value.value === "string" ? value.value : null;
  if (value?.type !== "TemplateLiteral" || value.expressions.length > 0)
    return null;
  return value.quasis[0]?.value.cooked ?? null;
}

/** The module a call loads (`require("os")`, `import("os")`), if any. */
function requireSource(value: EsNode): string | null {
  if (value.type === "ImportExpression") return stringValue(value.source);
  if (value.type !== "CallExpression") return null;
  const { callee } = value;
  const name =
    callee.type === "Identifier" ? callee.name : propertyName(callee);
  return LOADERS.test(name ?? "") ? stringValue(value.arguments[0]) : null;
}

function importedName(definition: Scope.Definition): string | null {
  if (definition.type !== "ImportBinding") return null;
  const specifier = definition.node;
  if (specifier.type !== "ImportSpecifier") return null;
  const { imported } = specifier;
  return imported.type === "Identifier"
    ? imported.name
    : String(imported.value);
}

/** The name a destructuring property reads (`userAgent` for `{ userAgent: agent }`). */
function keyName(property: PatternProperty): string | null {
  if (property.type !== "Property") return null;
  const { key } = property;
  if (key.type === "Identifier" && !property.computed) return key.name;
  return key.type === "Literal" && typeof key.value === "string"
    ? key.value
    : null;
}

/** The expression inside TypeScript's wrappers (`"/etc" as const`). */
function unwrapped(value: EsNode): EsNode {
  if (!TYPE_WRAPPERS.has(value.type)) return value;
  const inner: unknown = Reflect.get(value, "expression");
  return isNode(inner) ? unwrapped(inner) : value;
}

/** Whether `parent` hands on the value of its child `value` unchanged. */
function handsOn(parent: Node, value: EsNode): boolean {
  if (parent.type === "ConditionalExpression") return parent.test !== value;
  if (parent.type === "SequenceExpression")
    return parent.expressions.at(-1) === value;
  return HANDS_ON.has(parent.type);
}

/** The outermost node that holds the value of `value` (`await import("fs")`). */
function passedOn(value: EsNode): EsNode {
  let at = value;
  let parent = parentOf(at);
  while (parent && handsOn(parent, at)) {
    at = parent;
    parent = parentOf(at);
  }
  return at;
}

/** The pattern a value is bound to (`const x = value`, `x = value`, `{ a = value }`). */
function boundTo(value: EsNode, parent: Node | null): EsNode | null {
  switch (parent?.type) {
    case "VariableDeclarator":
      return parent.init === value ? parent.id : null;
    case "AssignmentExpression":
      return parent.right === value && parent.operator === "="
        ? parent.left
        : null;
    case "AssignmentPattern":
      return parent.right === value ? parent.left : null;
    default:
      return null;
  }
}

/** `Reflect.get` for `Reflect.get(...)`: the object's and the method's name. */
function calledName(callee: EsNode): string {
  if (callee.type !== "MemberExpression") return "";
  const { object } = callee;
  const owner = object.type === "Identifier" ? object.name : "";
  return `${owner}.${propertyName(callee) ?? ""}`;
}

/** The member `parent` reads off `value` (`value.x`, `Reflect.get(value, "x")`). */
function memberRead(value: EsNode, parent: EsNode | null): MemberRead | null {
  if (parent?.type === "MemberExpression")
    return parent.object === value
      ? { name: propertyName(parent), read: parent }
      : null;
  if (parent?.type !== "CallExpression" || parent.arguments[0] !== value)
    return null;
  if (!MEMBER_READS.test(calledName(parent.callee))) return null;
  return { name: stringValue(parent.arguments[1]), read: parent };
}

/** Whether `value` is the object a stub writes to (`vi.spyOn(navigator, ...)`). */
function stubs(value: EsNode, parent: EsNode | null): boolean {
  if (parent?.type !== "CallExpression" || parent.arguments[0] !== value)
    return false;
  const name = propertyName(parent.callee) ?? "";
  if (STUBS.test(name)) return true;
  return WRITES.test(name) && parentOf(parent)?.type === "ExpressionStatement";
}

/** The expressions a path starts with (`"/usr"` for `join("/usr", name)`). */
function pathStarts(value: EsNode): (EsNode | undefined)[] {
  switch (value.type) {
    case "BinaryExpression":
      return value.operator === "+" && value.left.type !== "PrivateIdentifier"
        ? [value.left]
        : [];
    case "CallExpression":
    case "NewExpression":
      return [value.arguments[0]];
    case "ConditionalExpression":
      return [value.consequent, value.alternate];
    case "LogicalExpression":
      return [value.left, value.right];
    case "TemplateLiteral":
      return [value.expressions[0]];
    default:
      return [];
  }
}

function moduleKind(source: string): Kind | null {
  return MODULE_KINDS.find(([pattern]) => pattern.test(source))?.[1] ?? null;
}

/** What a name a module is bound to holds: `os` and `child_process` give `read`. */
function boundModule(kind: Kind): Kind {
  return kind === "environment" ? "read" : kind;
}

/** What an imported binding is (`Platform` of react-native: read). */
function importKind(definition: Scope.Definition): Kind | null {
  if (definition.type !== "ImportBinding") return null;
  const kind = moduleKind(String(definition.parent.source.value));
  const name = importedName(definition);
  if (kind === null || name === null || name === "default")
    return kind && boundModule(kind);
  return MEMBERS[kind](name);
}

/** Whether `parent` writes or deletes `value` (`globalThis.navigator = stub`). */
function isWritten(value: EsNode, parent: EsNode | null): boolean {
  if (parent?.type === "UnaryExpression") return parent.operator === "delete";
  return parent?.type === "AssignmentExpression" && parent.left === value;
}

/** Whether a name stands in a type (`let agent: typeof navigator`). */
function inType(identifier: EsNode): boolean {
  const parent = parentOf(identifier);
  return parent !== null && TYPE_QUERY.has(parent.type);
}

/** What a reference's value is: a global or an import the rule knows. */
function referenceKind(reference: Scope.Reference): Kind | null {
  if (reference.isWriteOnly() || inType(reference.identifier)) return null;
  const definition = reference.resolved?.defs[0];
  if (definition === undefined)
    return GLOBALS.get(reference.identifier.name) ?? null;
  return importKind(definition);
}

/** Where the values of one file read the environment (see the module doc). */
class EnvironmentReads {
  readonly #sourceCode: SourceCode;
  readonly #followed = new Set<Scope.Variable>();

  constructor(sourceCode: SourceCode) {
    this.#sourceCode = sourceCode;
  }

  /** Every read: from the globals and imports, loaded modules, `import.meta`. */
  all(
    references: readonly Scope.Reference[],
    values: readonly Node[],
  ): EsNode[] {
    const reads = [
      ...references.flatMap((reference) => {
        const kind = referenceKind(reference);
        return kind === null ? [] : this.of(kind, reference.identifier);
      }),
      ...values.flatMap((value) => {
        if (value.type === "MetaProperty") return this.of("meta", value);
        const kind = moduleKind(requireSource(value) ?? "");
        return kind === null ? [] : this.of(kind, value);
      }),
    ];
    return [...new Set(reads)];
  }

  /** The places where the `kind` value at `value` reads the environment. */
  of(kind: Kind, value: EsNode): EsNode[] {
    if (kind === "read") return [value];
    if (kind === "process") return isWriteTarget(value) ? [] : [value];
    const at = passedOn(value);
    const parent = parentOf(at);
    if (isWritten(at, parent)) return [];
    const member = memberRead(at, parent);
    if (member !== null) return this.#member(kind, member, at);
    const target = boundTo(at, parent) ?? this.#parameterFor(at, parent);
    if (target !== null) return this.#bound(kind, target, at);
    return this.#reads(kind, at, parent) ? [at] : [];
  }

  /** A member read off the `kind` value at `value`. */
  #member(kind: Kind, { name, read }: MemberRead, value: EsNode): EsNode[] {
    if (name === null) return this.#reads(kind, value, null) ? [value] : [];
    const child = MEMBERS[kind](name);
    return child === null ? [] : this.of(child, read);
  }

  /** A `kind` value bound to `target`; `value` is where the binding reads it. */
  #bound(kind: Kind, target: EsNode, value: EsNode): EsNode[] {
    if (target.type === "Identifier")
      return this.#references(boundModule(kind), target);
    if (target.type === "AssignmentPattern")
      return this.#bound(kind, target.left, value);
    if (target.type !== "ObjectPattern")
      return this.#reads(kind, value, null) ? [value] : [];
    return target.properties.flatMap((property) =>
      this.#destructured(kind, property, value),
    );
  }

  #destructured(
    kind: Kind,
    property: PatternProperty,
    value: EsNode,
  ): EsNode[] {
    const name = keyName(property);
    if (name === null || property.type !== "Property")
      return this.#reads(kind, value, null) ? [value] : [];
    const child = MEMBERS[kind](name);
    if (child === null) return [];
    if (child === "read" && !MODULES.has(kind)) return [value];
    return this.#bound(child, property.value, value);
  }

  /** Where a variable that holds a `kind` value is used (every use once). */
  #references(kind: Kind, identifier: EsNode): EsNode[] {
    const variable = this.#variableOf(identifier);
    if (variable === null || this.#followed.has(variable)) return [];
    this.#followed.add(variable);
    return variable.references
      .filter((reference) => reference.isRead())
      .flatMap((reference) => this.of(kind, reference.identifier));
  }

  /** Whether a use other than a member read or a binding reads the environment. */
  #reads(kind: Kind, value: EsNode, parent: EsNode | null): boolean {
    if (kind === "environment") return true;
    if (kind === "navigator") return !stubs(value, parent);
    return (
      kind === "fileFunction" &&
      parent?.type === "CallExpression" &&
      parent.callee === value &&
      this.#absolute(parent.arguments[0], 0)
    );
  }

  /** Whether a path is absolute: written so, held by a variable or built from one. */
  #absolute(path: EsNode | null | undefined, depth: number): boolean {
    if (!path || depth > PATH_DEPTH) return false;
    const value = unwrapped(path);
    const text =
      value.type === "TemplateLiteral"
        ? (value.quasis[0]?.value.cooked ?? "")
        : stringValue(value);
    if (text) return ABSOLUTE_PATH.test(text);
    const starts =
      value.type === "Identifier" ? this.#valuesOf(value) : pathStarts(value);
    return starts.some((start) => this.#absolute(start, depth + 1));
  }

  /**
   * The values a name may hold: a variable's declared value
   * (`const ROOT = "/etc"`), a parameter's default and the arguments of the
   * file's calls of its function (`filesIn("/etc")`).
   */
  #valuesOf(identifier: EsNode): (EsNode | null | undefined)[] {
    const definition = this.#variableOf(identifier)?.defs[0];
    if (definition?.type === "Variable")
      return definition.node.id === definition.name
        ? [definition.node.init]
        : [];
    if (definition?.type !== "Parameter") return [];
    const { node: fn, name } = definition;
    const index = fn.params.findIndex(
      (param) =>
        param === name ||
        (param.type === "AssignmentPattern" && param.left === name),
    );
    const param = fn.params[index];
    return [
      param?.type === "AssignmentPattern" ? param.right : undefined,
      ...this.#callsOf(fn).map((call) => call.arguments[index]),
    ];
  }

  /** The file's calls of a function (`f(...)` of `function f` or `const f = ...`). */
  #callsOf(fn: EsNode): CallNode[] {
    const holder = fn.type === "FunctionDeclaration" ? fn : bindingHolder(fn);
    if (holder?.type !== fn.type && holder?.type !== "VariableDeclarator")
      return [];
    return this.#sourceCode
      .getDeclaredVariables(holder)
      .flatMap(({ references }) => references)
      .flatMap(({ identifier }) => {
        const parent = parentOf(identifier);
        return parent?.type === "CallExpression" && parent.callee === identifier
          ? [parent]
          : [];
      });
  }

  /** The parameter of a function of the file a value is handed to (`probe(fs)`). */
  #parameterFor(value: EsNode, parent: EsNode | null): EsNode | null {
    if (parent?.type !== "CallExpression" || parent.callee === value)
      return null;
    const fn = this.#functionOf(parent.callee);
    const index = parent.arguments.findIndex((argument) => argument === value);
    const param = fn?.params[index];
    return param?.type === "AssignmentPattern" ? param.left : (param ?? null);
  }

  /** The function of the file a name holds (`function f` or `const f = () => ...`). */
  #functionOf(callee: EsNode): FunctionNode | null {
    const definition = this.#variableOf(callee)?.defs[0];
    let value: EsNode | null | undefined = null;
    if (definition?.type === "Variable") value = definition.node.init;
    else if (definition?.type === "FunctionName") value = definition.node;
    return value && isFunction(value) ? value : null;
  }

  #variableOf(identifier: EsNode): Scope.Variable | null {
    if (identifier.type !== "Identifier") return null;
    const { name } = identifier;
    let scope: Scope.Scope | null = this.#sourceCode.getScope(identifier);
    for (; scope; scope = scope.upper) {
      const variable = scope.set.get(name);
      if (variable !== undefined) return variable;
    }
    return null;
  }
}

/** Whether an assignment exports (`module.exports = ...`, `exports.f = ...`). */
function exportsValue(assignment: EsNode): boolean {
  if (assignment.type !== "AssignmentExpression") return false;
  const name = rootName(assignment.left);
  return name === "module" || name === "exports";
}

/** Whether a reference only exports a binding (`export { f }`, `module.exports = f`). */
function exports(reference: Scope.Reference): boolean {
  const parent = parentOf(reference.identifier);
  if (parent === null) return false;
  if (parent.type === "ExportSpecifier") return true;
  if (parent.type === "ExportDefaultDeclaration") return true;
  return (
    parent.type === "AssignmentExpression" &&
    parent.right === reference.identifier &&
    exportsValue(parent)
  );
}

/** Whether a reference hands a function to a test or hook (`afterEach(cleanUp)`). */
function defersArgument(reference: Scope.Reference): boolean {
  const parent = parentOf(reference.identifier);
  return (
    parent?.type === "CallExpression" &&
    parent.callee !== reference.identifier &&
    defers(parent)
  );
}

/**
 * Whether a reference uses a binding where it runs: not only declares or
 * exports it, nor hands it to a test or hook.
 */
function uses(reference: Scope.Reference): boolean {
  if (reference.isWrite() && !reference.isRead()) return false;
  return !exports(reference) && !defersArgument(reference);
}

/** The node a function value ends in (a declarator, a class, an export). */
function bindingHolder(fn: EsNode): Node | null {
  let holder = parentOf(fn);
  while (holder && VALUE_HOLDERS.has(holder.type)) holder = parentOf(holder);
  return holder;
}

/** Which functions of a file run while it is collected. */
class Collection {
  readonly #sourceCode: SourceCode;
  readonly #collected = new Set<FunctionNode>();

  constructor(sourceCode: SourceCode, functions: readonly FunctionNode[]) {
    this.#sourceCode = sourceCode;
    let changed = true;
    while (changed) {
      changed = false;
      for (const fn of functions)
        if (!this.#collected.has(fn) && this.#runsWhenCollected(fn)) {
          this.#collected.add(fn);
          changed = true;
        }
    }
  }

  /** Whether `value` runs while the file is collected. */
  runs(value: EsNode): boolean {
    const fn = enclosingFunction(value);
    return fn === null || this.#collected.has(fn);
  }

  #runsWhenCollected(fn: FunctionNode): boolean {
    const { parent } = fn;
    if (parent.type === "CallExpression" || parent.type === "NewExpression")
      return (parent.callee === fn || !defers(parent)) && this.runs(parent);
    const bindings = this.#bindingsOf(fn);
    if (bindings === null) return this.runs(parent);
    return bindings.some((variable) =>
      variable.references.some(
        (reference) => uses(reference) && this.runs(reference.identifier),
      ),
    );
  }

  /** The variables a function is reached by; null where it has none. */
  #bindingsOf(fn: FunctionNode): Scope.Variable[] | null {
    const declared = (holder: Node) =>
      this.#sourceCode.getDeclaredVariables(holder);
    if (fn.type === "FunctionDeclaration")
      return declared(fn).filter((variable) =>
        variable.defs.some(({ type }) => type === "FunctionName"),
      );
    const holder = bindingHolder(fn);
    if (holder === null) return null;
    if (holder.type === "VariableDeclarator") return declared(holder);
    if (holder.type === "ClassDeclaration") return declared(holder);
    const exported =
      holder.type === "ExportDefaultDeclaration" || exportsValue(holder);
    return exported ? [] : null;
  }
}

/** The rule: reports environment reads in code that runs at collection. */
const collectionReadsNoEnvironment: Rule.RuleModule = {
  meta: {
    type: "problem",
    docs: {
      description:
        "Code that runs while a test file is collected reads no environment.",
    },
    schema: [],
  },
  create(context) {
    const functions: FunctionNode[] = [];
    const values: Node[] = [];
    const keepFunction = (value: FunctionNode) => {
      functions.push(value);
    };
    const keepValue = (value: Node) => {
      values.push(value);
    };
    return {
      FunctionDeclaration: keepFunction,
      FunctionExpression: keepFunction,
      ArrowFunctionExpression: keepFunction,
      CallExpression: keepValue,
      ImportExpression: keepValue,
      "MetaProperty[meta.name='import']": keepValue,
      "Program:exit"() {
        const { sourceCode } = context;
        const collection = new Collection(sourceCode, functions);
        const reads = new EnvironmentReads(sourceCode).all(
          sourceCode.scopeManager.scopes.flatMap((scope) => scope.references),
          values,
        );
        for (const read of reads)
          if (collection.runs(read))
            context.report({ node: node(read), message: MESSAGE });
      },
    };
  },
};

/** The plugin that holds the rule (`opencuria/collection-reads-no-environment`). */
export const collectionPlugin = {
  rules: { "collection-reads-no-environment": collectionReadsNoEnvironment },
};
