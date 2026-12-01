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
  props: Record<string, any>;
}
type Layout = (
  props: Partial<AgentActivitySnapshot>,
  environment: { isStale?: boolean; colorScheme: "dark" },
) => Record<string, Node>;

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

const source = (AgentActivity as unknown as { layout: string }).layout;
const layout = new Function(...Object.keys(runtime), `return ${source}`)(
  ...Object.values(runtime),
) as Layout;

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
  if (!node || typeof node !== "object" || !("props" in node)) return [];
  const element = node as Node;
  return [
    ...(element.type === type ? [element] : []),
    ...find(element.props.children, type),
  ];
}

const header = (view: Record<string, Node>) =>
  find(view.expandedCenter, "Text")[0]!.props.children;
const glyphs = (view: Record<string, Node>) =>
  find(view.expandedBottom, "Image").map((image) => image.props.systemName);
const trailing = (view: Record<string, Node>) =>
  find(view.compactTrailing, "Text")[0]!.props.children;

describe("Agent Live Activity layout", () => {
  it("compiles into a self-contained widget function", () => {
    expect(typeof source).toBe("string");
    expect(source.startsWith("function")).toBe(true);
  });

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
      expect(find(view.minimal, "Image")[0]!.props.systemName).toBe(glyph);
      expect(find(view.compactLeading, "Image")[0]!.props.systemName).toBe(
        glyph,
      );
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
    expect(
      find(view.banner, "Link").map((link) => link.props.destination),
    ).toEqual([chat("Question"), chat("Tests"), chat("Docs")]);
    expect(view.banner.props.modifiers).toContainEqual({
      widgetURL: chat("Question"),
    });
    // A checked-off row shows when its run finished.
    const times = find(view.banner, "Text").filter((text) => text.props.date);
    expect(times.map((text) => text.props.date.toISOString())).toEqual([
      "2026-12-01T12:00:00.000Z",
    ]);
    expect(times[0]!.props.dateStyle).toBe("time");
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
    expect(find(undecryptable.banner, "Link")).toEqual([]);
  });
});
