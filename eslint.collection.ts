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
 * `jest.requireActual`). Reading the repository's files stays allowed: a
 * table of committed files is the same everywhere, and a missing file fails
 * the file loudly.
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

const MESSAGE =
  "Code that runs while a test file is collected (its top level, suite bodies, tables, mock factories and the functions they call) reads no environment: process, import.meta.env, Platform, navigator's platform fields, node:os, node:child_process, file probes (existsSync, stat, access) or reads of absolute paths. The tests a file registers would depend on where it runs, and no runner reports a test it never got. Read it in a test or hook; a test that needs what CI lacks skips itself (context.skip(condition, note), runtimeSkips).";

/** Calls whose function runs after collection: a test's body, a hook. */
const TESTS = /^(it|test|bench)$/;
const HOOKS = /^(beforeAll|afterAll|beforeEach|afterEach)$/;
/** Modules every use of which reads the environment. */
const ENVIRONMENT_MODULES = /^(node:)?(os|child_process|process)$/;
const FILE_SYSTEM_MODULES = /^(node:)?fs(\/promises)?$/;
/** File system calls that probe what a machine has instead of reading a file. */
const FILE_PROBES = /^(exists|access|stat|lstat|statfs)(Sync)?$/;
const ABSOLUTE_PATH = /^(\/|~|[A-Za-z]:[\\/]|file:)/;
/** Calls that load a module: `require`, `jest.requireActual`, `vi.importActual`. */
const LOADERS = /^(require|requireActual|requireMock|importActual|importMock)$/;
const NAVIGATOR_FIELDS =
  /^(platform|userAgent|userAgentData|hardwareConcurrency|language|languages|appVersion|oscpu|deviceMemory)$/;
const GLOBAL_OBJECTS = /^(globalThis|global|window|self)$/;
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

/** The member a value is read through (`existsSync` for `fs.existsSync`). */
function memberOf(value: EsNode): string | null {
  const parent = parentOf(value);
  return parent?.type === "MemberExpression" && parent.object === value
    ? propertyName(parent)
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

/** The first argument of the call whose callee chain starts at `value`. */
function firstArgument(value: EsNode): EsNode | undefined {
  const top = chainTop(value);
  const call = parentOf(top);
  return call?.type === "CallExpression" && call.callee === top
    ? call.arguments[0]
    : undefined;
}

/**
 * Whether `name` of `fs` (null: the module) used at `value` probes a file or
 * reads an absolute path (`readdirSync("/opt/tools")`).
 */
function fileSystemRead(name: string | null, value: EsNode): boolean {
  const member = name ?? memberOf(value);
  const promises = member === "promises";
  const holder = promises && name === null ? parentOf(value) : value;
  const call = promises ? holder && memberOf(holder) : member;
  if (FILE_PROBES.test(call ?? "")) return true;
  return ABSOLUTE_PATH.test(stringValue(firstArgument(value)) ?? "");
}

/** Whether `name` of `module` (null: the whole module) reads the environment. */
function readsEnvironment(
  module: string,
  name: string | null,
  value: EsNode,
): boolean {
  if (ENVIRONMENT_MODULES.test(module)) return true;
  if (FILE_SYSTEM_MODULES.test(module)) return fileSystemRead(name, value);
  return module === "react-native" && (name ?? memberOf(value)) === "Platform";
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

/** `"os"` for `require("os")`, `import("os")`, `await import("os")`, `require("os").x`. */
function moduleLoaded(value: EsNode | null | undefined): string | null {
  if (!value) return null;
  if (value.type === "AwaitExpression") return moduleLoaded(value.argument);
  if (value.type === "MemberExpression") return moduleLoaded(value.object);
  return requireSource(value);
}

/** The module member a required binding holds, null for the whole module. */
function requiredName(declarator: EsNode, variable: string): string | null {
  if (declarator.type !== "VariableDeclarator") return null;
  const { id, init } = declarator;
  if (id.type !== "ObjectPattern")
    return init?.type === "MemberExpression" ? propertyName(init) : null;
  const property = id.properties.find(
    (entry) =>
      entry.type === "Property" &&
      entry.value.type === "Identifier" &&
      entry.value.name === variable,
  );
  return property?.type === "Property" && property.key.type === "Identifier"
    ? property.key.name
    : null;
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

function bindingRead(
  definition: Scope.Definition,
  identifier: EsNode,
): boolean {
  if (definition.type === "ImportBinding") {
    const source = String(definition.parent.source.value);
    return readsEnvironment(source, importedName(definition), identifier);
  }
  if (definition.type !== "Variable") return false;
  const module = moduleLoaded(definition.node.init);
  if (module === null) return false;
  const name = requiredName(definition.node, definition.name.name);
  return readsEnvironment(module, name, identifier);
}

/** Whether a global (`process`, `navigator.platform`) read reads the environment. */
function globalRead(name: string, value: EsNode): boolean {
  if (name === "process") return !isWriteTarget(value);
  return name === "navigator" && NAVIGATOR_FIELDS.test(memberOf(value) ?? "");
}

/** Whether a reference reads the environment (see the module doc). */
function referenceReads(reference: Scope.Reference): boolean {
  if (reference.isWriteOnly()) return false;
  const { identifier } = reference;
  const definition = reference.resolved?.defs[0];
  if (definition === undefined) return globalRead(identifier.name, identifier);
  return bindingRead(definition, identifier);
}

/** `import.meta.env`, `globalThis.process`, `window.navigator.platform`. */
function memberReads(member: EsNode): boolean {
  if (member.type !== "MemberExpression") return false;
  const { object } = member;
  const name = propertyName(member) ?? "";
  if (object.type === "MetaProperty") return name === "env";
  const onGlobal =
    object.type === "Identifier" && GLOBAL_OBJECTS.test(object.name);
  return onGlobal && globalRead(name, member);
}

/** `require("os").platform()`: a module no binding holds. */
function loadReads(value: EsNode): boolean {
  const source = requireSource(value);
  if (source === null) return false;
  const parent = parentOf(value);
  const loaded = parent?.type === "AwaitExpression" ? parent : value;
  const bound = parentOf(loaded)?.type === "VariableDeclarator";
  return !bound && readsEnvironment(source, null, loaded);
}

/** Whether an expression no reference shows reads the environment. */
function expressionReads(value: Node): boolean {
  return memberReads(value) || loadReads(value);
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
function bindingHolder(fn: FunctionNode): Node | null {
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
    const expressions: Node[] = [];
    const keepFunction = (value: FunctionNode) => {
      functions.push(value);
    };
    const keepExpression = (value: Node) => {
      expressions.push(value);
    };
    return {
      FunctionDeclaration: keepFunction,
      FunctionExpression: keepFunction,
      ArrowFunctionExpression: keepFunction,
      MemberExpression: keepExpression,
      CallExpression: keepExpression,
      ImportExpression: keepExpression,
      "Program:exit"() {
        const { sourceCode } = context;
        const collection = new Collection(sourceCode, functions);
        const reads = [
          ...sourceCode.scopeManager.scopes
            .flatMap((scope) => scope.references)
            .filter(referenceReads)
            .map((reference) => node(reference.identifier)),
          ...expressions.filter(expressionReads),
        ];
        for (const read of reads)
          if (collection.runs(read))
            context.report({ node: read, message: MESSAGE });
      },
    };
  },
};

/** The plugin that holds the rule (`opencuria/collection-reads-no-environment`). */
export const collectionPlugin = {
  rules: { "collection-reads-no-environment": collectionReadsNoEnvironment },
};
