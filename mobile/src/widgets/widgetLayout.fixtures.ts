/**
 * A harness for expo-widgets layouts: the "widget" Babel directive turns a
 * layout function into source text that Expo's widget extension runs with
 * only the SwiftUI components and modifiers as globals.
 */
import { join } from "node:path";
import { runInNewContext } from "node:vm";

/** A view of a compiled layout: its component name and props. */
export interface WidgetNode {
  type: string;
  props: Record<string, unknown>;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isNode(value: unknown): value is WidgetNode {
  return (
    isRecord(value) &&
    typeof value["type"] === "string" &&
    isRecord(value["props"])
  );
}

/** Runs code in a fresh context that has only `globals` (and JS built-ins). */
function evaluate(
  code: string,
  globals: Record<string, unknown> = {},
): unknown {
  const result: unknown = runInNewContext(code, { ...globals });
  return result;
}

/**
 * Only what Expo's widget extension provides: the SwiftUI components (as
 * their names) and modifiers (recording their argument) as globals, plus the
 * JSX runtime. Anything else the compiled layout needs throws.
 */
export function widgetRuntime(
  components: readonly string[],
  modifiers: readonly string[],
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  const node = (type: string, props: Record<string, unknown>) => ({
    type,
    props,
  });
  return {
    _jsx: node,
    _jsxs: node,
    ...Object.fromEntries(components.map((name) => [name, name])),
    ...Object.fromEntries(
      modifiers.map((name) => [
        name,
        (...args: unknown[]) => ({ [name]: args.length > 1 ? args : args[0] }),
      ]),
    ),
    ...extra,
  };
}

/** The layout function compiled from the source text expo-widgets keeps. */
export function compileLayout(
  kept: unknown,
  runtime: Record<string, unknown>,
): (...args: unknown[]) => unknown {
  const source = typeof kept === "string" ? kept : "";
  const compiled = evaluate(`(${source})`, runtime);
  return (...args) => {
    if (typeof compiled !== "function") throw new Error("no layout function");
    const result: unknown = Reflect.apply(compiled, undefined, args);
    return result;
  };
}

/** Every node of *type* below *node*, in order. */
export function findNodes(node: unknown, type: string): WidgetNode[] {
  if (Array.isArray(node))
    return node.flatMap((child) => findNodes(child, type));
  if (!isNode(node)) return [];
  return [
    ...(node.type === type ? [node] : []),
    ...findNodes(node.props["children"], type),
  ];
}

/** The first node of *type* below *node*. */
export function findNode(node: unknown, type: string): WidgetNode {
  const found = findNodes(node, type)[0];
  if (!found) throw new Error(`no ${type} node`);
  return found;
}

/** A node of the Babel AST, read field by field. */
type AstNode = Record<string, unknown>;

/** The parts of @babel/core this harness uses. */
interface BabelCore {
  transformFileSync(file: string, options: object): { code?: string | null };
  parseSync(code: string, options: object): object | null;
  traverse(
    ast: object | null,
    visitors: Record<string, (path: BabelPath) => void>,
  ): void;
}
interface BabelPath {
  node: AstNode;
  scope: { globals: Record<string, unknown> };
}

/** The Babel core babel-preset-expo (and with it Metro) compiles the app with. */
function appBabel(): BabelCore {
  return jest.requireActual<BabelCore>(
    require.resolve("@babel/core", {
      paths: [require.resolve("babel-preset-expo")],
    }),
  );
}

/** A field of an AST node that is itself a node, or null. */
function child(node: AstNode, key: string): AstNode | null {
  const value = node[key];
  return isRecord(value) ? value : null;
}

/**
 * The layout string Metro builds for iOS from the module `file` (absolute).
 * Jest compiles for Node; the app's Babel profiles may turn syntax into
 * helpers (`_slicedToArray`).
 */
export function metroLayout(
  file: string,
  engine: "hermes" | undefined,
): string {
  const babel = appBabel();
  const code =
    babel.transformFileSync(file, {
      configFile: join(__dirname, "../../babel.config.cjs"),
      babelrc: false,
      caller: {
        name: "metro",
        bundler: "metro",
        platform: "ios",
        engine,
        isDev: false,
      },
    }).code ?? "";
  let literal = "";
  babel.traverse(babel.parseSync(code, { configFile: false, babelrc: false }), {
    VariableDeclarator(path) {
      const init = child(path.node, "init");
      if (child(path.node, "id")?.["name"] !== "layout" || !init) return;
      literal = code.slice(Number(init["start"]), Number(init["end"]));
    },
  });
  return String(evaluate(literal));
}

/** Names the code reads without defining them. */
export function freeNames(code: string): string[] {
  const babel = appBabel();
  let names: string[] = [];
  babel.traverse(
    babel.parseSync(`(${code})`, { configFile: false, babelrc: false }),
    {
      Program(path) {
        names = Object.keys(path.scope.globals);
      },
    },
  );
  return names;
}
