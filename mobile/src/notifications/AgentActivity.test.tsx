import { join } from "node:path";
import { runInNewContext } from "node:vm";
import type {
  AgentActivityRow,
  AgentActivitySnapshot,
} from "@opencuria/client/types/account";
import { AgentActivity } from "./AgentActivity";

jest.mock("@expo/ui/swift-ui", () => ({}));
jest.mock("@expo/ui/swift-ui/modifiers", () => ({}));
jest.mock("expo-widgets", () => ({
  createLiveActivity: (name: string, layout: unknown) => ({ name, layout }),
}));

interface Node {
  type: string;
  props: Record<string, unknown>;
}
type View = Record<string, Node>;
type Layout = (
  props: Partial<AgentActivitySnapshot>,
  environment: { isStale?: boolean; colorScheme: "dark" },
) => View;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNode(value: unknown): value is Node {
  return (
    isRecord(value) &&
    typeof value["type"] === "string" &&
    isRecord(value["props"])
  );
}

/** Runs code in a fresh context that has only `globals` (and JS built-ins). */
function evaluate(code: string, globals: Record<string, unknown> = {}) {
  const result: unknown = runInNewContext(code, { ...globals });
  return result;
}

/**
 * Only what Expo's widget extension provides: the SwiftUI components and
 * modifiers as globals, plus the JSX runtime. Anything else the compiled
 * layout needs (a Babel helper, an imported function) throws here.
 */
const runtime: Record<string, unknown> = {
  _jsx: (type: string, props: Record<string, unknown>) => ({ type, props }),
  _jsxs: (type: string, props: Record<string, unknown>) => ({ type, props }),
  ...Object.fromEntries(
    ["HStack", "Image", "Link", "Spacer", "Text", "VStack"].map((name) => [
      name,
      name,
    ]),
  ),
  ...Object.fromEntries(
    ["font", "foregroundStyle", "lineLimit", "padding", "widgetURL"].map(
      (name) => [name, (value: unknown) => ({ [name]: value })],
    ),
  ),
};

/** What the mocked createLiveActivity kept: the widget function's source. */
const kept: unknown = Reflect.get(AgentActivity, "layout");
const source = typeof kept === "string" ? kept : "";

const compiled = evaluate(`(${source})`, runtime);

/** The compiled layout, with its views checked to be nodes. */
const layout: Layout = (props, environment) => {
  if (typeof compiled !== "function") throw new Error("no layout function");
  const result: unknown = Reflect.apply(compiled, undefined, [
    props,
    environment,
  ]);
  if (!isRecord(result)) throw new Error("the layout returned no views");
  return Object.fromEntries(
    Object.entries(result).map(([slot, node]) => {
      if (!isNode(node)) throw new Error(`${slot} is not a view`);
      return [slot, node];
    }),
  );
};

/** The view in one of the activity's slots. */
function slot(view: View, name: string): Node {
  const node = view[name];
  if (!node) throw new Error(`no ${name} view`);
  return node;
}

const deviceId = "11111111-1111-4111-8111-111111111111";
const organizationId = "22222222-2222-4222-8222-222222222222";
const finishedAt = "2026-12-01T12:00:00Z";

function row(
  title: string,
  phase: AgentActivityRow["phase"],
  finished: string | null = null,
): AgentActivityRow {
  return {
    sessionId: `session-${title}`,
    workspaceId: "workspace",
    title,
    workspaceName: "Workspace",
    phase,
    finishedAt: finished,
  };
}

function render(
  activities: AgentActivityRow[],
  counts: { active: number; finished: number },
  isStale = false,
) {
  return layout(
    {
      deviceId,
      organizationId,
      activeCount: counts.active,
      finishedCount: counts.finished,
      activities,
      updatedAt: finishedAt,
    },
    { isStale, colorScheme: "dark" },
  );
}

/** Every node of *type* below *node*, in order. */
function find(node: unknown, type: string): Node[] {
  if (Array.isArray(node)) return node.flatMap((child) => find(child, type));
  if (!isNode(node)) return [];
  return [
    ...(node.type === type ? [node] : []),
    ...find(node.props["children"], type),
  ];
}

/** The first node of *type* below *node*. */
function findFirst(node: unknown, type: string): Node {
  const found = find(node, type)[0];
  if (!found) throw new Error(`no ${type} node`);
  return found;
}

const header = (view: View) =>
  findFirst(slot(view, "expandedCenter"), "Text").props["children"];
const glyphs = (view: View) =>
  find(slot(view, "expandedBottom"), "Image").map(
    (image) => image.props["systemName"],
  );
const trailing = (view: View) =>
  findFirst(slot(view, "compactTrailing"), "Text").props["children"];

/** A node of the Babel AST, read field by field. */
type AstNode = Record<string, unknown>;

/** The parts of @babel/core this test uses. */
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
 * The layout string Metro builds for iOS. Jest compiles for Node; the app's
 * Babel profiles may turn syntax into helpers (`_slicedToArray`).
 */
function metroLayout(engine: "hermes" | undefined): string {
  const babel = appBabel();
  const code =
    babel.transformFileSync(join(__dirname, "AgentActivity.tsx"), {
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
function freeNames(code: string): string[] {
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

describe("Agent Live Activity layout", () => {
  it("compiles into a self-contained widget function", () => {
    expect(typeof kept).toBe("string");
    expect(source.startsWith("function")).toBe(true);
  });

  it.each([["hermes"], [undefined]] as const)(
    "uses only what the widget extension provides when Metro builds it (engine %s)",
    (engine) => {
      const names = freeNames(metroLayout(engine));
      expect(names).toContain("_jsx");
      expect(
        names.filter((name) => !(name in runtime) && !(name in globalThis)),
      ).toEqual([]);
    },
  );

  it("counts working and checked-off runs in the header", () => {
    const working = render(
      [row("Tests", "running"), row("Docs", "completed", finishedAt)],
      { active: 1, finished: 1 },
    );
    expect(header(working)).toBe("1 agent working · 1 done");
    expect(glyphs(working)).toEqual(["circle.dashed", "checkmark.circle.fill"]);
    expect(trailing(working)).toBe("1");
    const finished = render([row("A", "completed", finishedAt)], {
      active: 0,
      finished: 2,
    });
    expect(header(finished)).toBe("2 agents finished");
    expect(trailing(finished)).toBe("2");
    expect(
      header(render([row("A", "running")], { active: 3, finished: 0 })),
    ).toBe("3 agents working");
  });

  it.each([
    ["completed", "Agent finished", "checkmark.circle.fill"],
    ["error", "Agent run failed", "xmark.circle.fill"],
    ["interrupted", "Agent stopped", "stop.circle.fill"],
  ] as const)(
    "names a single %s run and checks it off",
    (phase, label, glyph) => {
      const view = render([row("A", phase, finishedAt)], {
        active: 0,
        finished: 1,
      });
      expect(header(view)).toBe(label);
      expect(glyphs(view)).toEqual([glyph]);
      expect(findFirst(slot(view, "minimal"), "Image").props).toHaveProperty(
        "systemName",
        glyph,
      );
      expect(
        findFirst(slot(view, "compactLeading"), "Image").props,
      ).toHaveProperty("systemName", glyph);
    },
  );

  it("puts attention first and links every row to its chat", () => {
    const view = render(
      [
        row("Question", "waiting_for_input"),
        row("Tests", "running"),
        row("Docs", "completed", finishedAt),
      ],
      { active: 2, finished: 4 },
    );
    const chat = (title: string) =>
      `opencuria:///?deviceId=${deviceId}&organizationId=${organizationId}&workspaceId=workspace&sessionId=session-${title}`;
    expect(header(view)).toBe("Needs your attention · 4 done");
    expect(glyphs(view)).toEqual([
      "exclamationmark.circle.fill",
      "circle.dashed",
      "checkmark.circle.fill",
    ]);
    const banner = slot(view, "banner");
    expect(
      find(banner, "Link").map((link) => link.props["destination"]),
    ).toEqual([chat("Question"), chat("Tests"), chat("Docs")]);
    expect(banner.props["modifiers"]).toContainEqual({
      widgetURL: chat("Question"),
    });
    // A checked-off row shows when its run finished.
    const times = find(banner, "Text").filter((text) => text.props["date"]);
    expect(times.map((text) => text.props["date"])).toEqual([
      new Date("2026-12-01T12:00:00.000Z"),
    ]);
    expect(times[0]?.props["dateStyle"]).toBe("time");
  });

  it("marks stale or undecryptable content as out of date", () => {
    const stale = render(
      [row("A", "running")],
      { active: 1, finished: 0 },
      true,
    );
    expect(header(stale)).toBe("Status out of date");
    expect(trailing(stale)).toBe("–");
    const undecryptable = layout({}, { colorScheme: "dark" });
    expect(header(undecryptable)).toBe("Status out of date");
    expect(find(slot(undecryptable, "banner"), "Link")).toEqual([]);
  });
});
