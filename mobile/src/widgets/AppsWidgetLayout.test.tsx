import { join } from "node:path";
import type { AppsWidgetApp, AppsWidgetSnapshot } from "./appsWidgetSnapshot";
import { AppsWidget } from "./AppsWidgetLayout";
import {
  compileLayout,
  findNode,
  findNodes,
  freeNames,
  isNode,
  metroLayout,
  widgetRuntime,
  type WidgetNode,
} from "./widgetLayout.fixtures";

jest.mock("@expo/ui/swift-ui", () => ({}));
jest.mock("@expo/ui/swift-ui/modifiers", () => ({}));
jest.mock("expo-widgets", () => ({
  createWidget: (name: string, layout: unknown) => ({ name, layout }),
}));

const runtime = widgetRuntime(
  [
    "Circle",
    "HStack",
    "Image",
    "Link",
    "Rectangle",
    "Text",
    "VStack",
    "ZStack",
  ],
  [
    "aspectRatio",
    "containerBackground",
    "createModifier",
    "font",
    "foregroundStyle",
    "frame",
    "lineLimit",
    "multilineTextAlignment",
    "padding",
    "redacted",
    "resizable",
    "truncationMode",
    "widgetAccentedRenderingMode",
    "widgetURL",
  ],
  { PlatformColor: (name: string) => ({ platformColor: name }) },
);

/** What the mocked createWidget kept: the widget function's source. */
const kept: unknown = Reflect.get(AppsWidget, "layout");
const compiled = compileLayout(kept, runtime);

type Family =
  | "systemSmall"
  | "systemMedium"
  | "systemLarge"
  | "systemExtraLarge";

function render(
  props: Partial<AppsWidgetSnapshot>,
  family: Family = "systemMedium",
): WidgetNode {
  const view = compiled(props, { widgetFamily: family });
  if (!isNode(view)) throw new Error("the layout returned no view");
  return view;
}

function app(
  id: string,
  order: number,
  extra: Partial<AppsWidgetApp> = {},
): AppsWidgetApp {
  return {
    id,
    name: `App ${id}`,
    url: `opencuria://apps/${id}`,
    isNew: false,
    order,
    ...extra,
  };
}

const texts = (view: WidgetNode) =>
  findNodes(view, "Text").map((text) => text.props["children"]);
const links = (view: WidgetNode) =>
  findNodes(view, "Link").map((link) => link.props["destination"]);
const modifiers = (node: WidgetNode): unknown[] =>
  Array.isArray(node.props["modifiers"]) ? node.props["modifiers"] : [];
/** A redacted placeholder label, shown before the first snapshot. */
const isPlaceholder = (text: WidgetNode) =>
  modifiers(text).some(
    (modifier) => JSON.stringify(modifier) === '{"redacted":"placeholder"}',
  );

describe("Apps widget layout", () => {
  it("compiles into a self-contained widget function", () => {
    expect(typeof kept).toBe("string");
    expect(Reflect.get(AppsWidget, "name")).toBe("OpenCuriaApps");
  });

  it.each([["hermes"], [undefined]] as const)(
    "uses only what the widget extension provides when Metro builds it (engine %s)",
    (engine) => {
      const names = freeNames(
        metroLayout(join(__dirname, "AppsWidgetLayout.tsx"), engine),
      );
      expect(
        names.filter((name) => !(name in runtime) && !(name in globalThis)),
      ).toEqual([]);
    },
  );

  it.each([
    ["systemSmall", 4],
    ["systemMedium", 8],
    ["systemLarge", 16],
    ["systemExtraLarge", 32],
  ] as const)(
    "fills a %s widget with %i placeholders before its first snapshot",
    (family, slots) => {
      const view = render({}, family);
      const placeholders = findNodes(view, "Text").filter(isPlaceholder);
      expect(placeholders).toHaveLength(slots);
      expect(modifiers(view)).toContainEqual({ widgetURL: "opencuria:///" });
    },
  );

  it("invites to sign in", () => {
    const view = render({
      status: "signedOut",
      apps: [],
      appsUrl: "opencuria://apps",
    });
    expect(texts(view)).toEqual(["Sign in to see your apps"]);
    expect(modifiers(view)).toContainEqual({ widgetURL: "opencuria://apps" });
  });

  it("explains an empty list, briefly on the small widget", () => {
    const medium = render({
      status: "ready",
      apps: [],
      appsUrl: "opencuria://apps",
    });
    expect(texts(medium)).toEqual([
      "No apps yet",
      "Apps you install in OpenCuria appear here.",
    ]);
    const small = render(
      { status: "ready", apps: [], appsUrl: "opencuria://apps" },
      "systemSmall",
    );
    expect(texts(small)).toEqual(["No apps yet"]);
  });

  it("links each app's tile to it, in their order, with a dot on new ones", () => {
    const view = render({
      status: "ready",
      appsUrl: "opencuria://apps",
      apps: [
        app("b", 1, { isNew: true }),
        app("a", 0, { icon: "file:///icons/a.png" }),
      ],
    });
    expect(links(view)).toEqual(["opencuria://apps/a", "opencuria://apps/b"]);
    expect(texts(view)).toEqual(["App a", "App b"]);
    expect(findNodes(view, "Circle")).toHaveLength(1);
    const images = findNodes(view, "Image");
    expect(images[0]?.props).toMatchObject({ uiImage: "file:///icons/a.png" });
    // An app without an icon gets OpenCuria's app tile.
    expect(images[1]?.props).toMatchObject({
      systemName: "square.grid.2x2.fill",
      size: 22,
    });
  });

  it("keeps the most recent apps that fit and previews the rest in a More tile", () => {
    // Most recently used first; the small widget holds four tiles.
    const apps = [
      app("d", 3),
      app("c", 2),
      app("b", 1),
      app("z", 9),
      app("a", 0),
    ];
    const view = render(
      { status: "ready", appsUrl: "opencuria://apps", apps },
      "systemSmall",
    );
    expect(links(view)).toEqual([
      "opencuria://apps/b",
      "opencuria://apps/c",
      "opencuria://apps/d",
      "opencuria://apps",
    ]);
    expect(texts(view)).toEqual(["App b", "App c", "App d", "More"]);
    const more = findNodes(view, "Link")[3];
    // The two left over as mini icons, the other two places empty.
    expect(findNodes(more, "Image")).toHaveLength(2);
  });

  it("fills a full widget without a More tile", () => {
    const apps = Array.from({ length: 4 }, (_, index) =>
      app(String(index), index),
    );
    const view = render(
      { status: "ready", appsUrl: "opencuria://apps", apps },
      "systemSmall",
    );
    expect(texts(view)).not.toContain("More");
    expect(links(view)).toHaveLength(4);
  });

  it("draws larger icons and labels on large widgets", () => {
    const view = render(
      { status: "ready", appsUrl: "opencuria://apps", apps: [app("a", 0)] },
      "systemLarge",
    );
    expect(findNode(view, "Image").props).toMatchObject({ size: 26 });
    expect(modifiers(findNode(view, "Text"))).toContainEqual({
      font: { size: 12 },
    });
    const medium = render({
      status: "ready",
      appsUrl: "opencuria://apps",
      apps: [app("a", 0)],
    });
    expect(modifiers(findNode(medium, "Text"))).toContainEqual({
      font: { size: 11 },
    });
  });
});
