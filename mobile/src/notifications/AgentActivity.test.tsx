import { join } from "node:path";
import { isRecord } from "@opencuria/chat-core/records";
import type {
  AgentActivityRow,
  AgentActivitySnapshot,
} from "@opencuria/client/types/account";
import {
  compileLayout,
  findNode,
  findNodes,
  freeNames,
  isNode,
  metroLayout,
  widgetRuntime,
  type WidgetNode,
} from "../widgets/widgetLayout.fixtures";
import { AgentActivity } from "./AgentActivity";

jest.mock("@expo/ui/swift-ui", () => ({}));
jest.mock("@expo/ui/swift-ui/modifiers", () => ({}));
jest.mock("expo-widgets", () => ({
  createLiveActivity: (name: string, layout: unknown) => ({ name, layout }),
}));

type Node = WidgetNode;
type View = Record<string, Node>;
type Layout = (
  props: Partial<AgentActivitySnapshot>,
  environment: { isStale?: boolean; colorScheme: "dark" },
) => View;

/**
 * Only what Expo's widget extension provides: the SwiftUI components and
 * modifiers as globals, plus the JSX runtime. Anything else the compiled
 * layout needs (a Babel helper, an imported function) throws here.
 */
const runtime = widgetRuntime(
  ["HStack", "Image", "Link", "Spacer", "Text", "VStack"],
  ["font", "foregroundStyle", "lineLimit", "padding", "widgetURL"],
);

/** What the mocked createLiveActivity kept: the widget function's source. */
const kept: unknown = Reflect.get(AgentActivity, "layout");
const source = typeof kept === "string" ? kept : "";

const compiled = compileLayout(kept, runtime);

/** The compiled layout, with its views checked to be nodes. */
const layout: Layout = (props, environment) => {
  const result = compiled(props, environment);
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

const find = findNodes;
const findFirst = findNode;

const header = (view: View) =>
  findFirst(slot(view, "expandedCenter"), "Text").props["children"];
const glyphs = (view: View) =>
  find(slot(view, "expandedBottom"), "Image").map(
    (image) => image.props["systemName"],
  );
const trailing = (view: View) =>
  findFirst(slot(view, "compactTrailing"), "Text").props["children"];

describe("Agent Live Activity layout", () => {
  it("compiles into a self-contained widget function", () => {
    expect(typeof kept).toBe("string");
    expect(source.startsWith("function")).toBe(true);
  });

  it.each([["hermes"], [undefined]] as const)(
    "uses only what the widget extension provides when Metro builds it (engine %s)",
    (engine) => {
      const names = freeNames(
        metroLayout(join(__dirname, "AgentActivity.tsx"), engine),
      );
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

  it("shows the last state even once iOS marks it stale", () => {
    const stale = render(
      [row("A", "running")],
      { active: 1, finished: 0 },
      true,
    );
    expect(header(stale)).toBe("1 agent working");
    expect(trailing(stale)).toBe("1");
    expect(glyphs(stale)).toEqual(["circle.dashed"]);
  });

  it("stays neutral while no state could be read yet", () => {
    const unknown = layout({}, { colorScheme: "dark" });
    expect(header(unknown)).toBe("Agent activity");
    expect(trailing(unknown)).toBe("");
    expect(find(slot(unknown, "banner"), "Link")).toEqual([]);
  });
});
