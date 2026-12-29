import { describe, expect, it } from "vitest";
import {
  PLUGIN_CATEGORIES,
  PLUGIN_ORIGINS,
  canTogglePlugin,
  pluginCategoryLabel,
  pluginInitial,
  pluginOriginLabel,
  pluginsByCategory,
  pluginsOfOrigin,
  registrySourceLabel,
  skillFilesLabel,
} from "../src/plugins";

describe("plugin availability", () => {
  const plugin = { enabled: true, published: true, org_enabled: false };

  it("only releases published, enabled shared plugins but always allows withdrawing", () => {
    expect(canTogglePlugin(plugin)).toBe(true);
    expect(canTogglePlugin({ ...plugin, enabled: false })).toBe(false);
    expect(
      canTogglePlugin({ ...plugin, enabled: false, org_enabled: true }),
    ).toBe(true);
    expect(canTogglePlugin({ ...plugin, scope: "personal" })).toBe(false);
  });
});

describe("plugin origins", () => {
  it("lists integrations first, then own plugins, each by name", () => {
    const plugins = [
      { name: "Zed", origin: "personal" as const },
      { name: "Notion", origin: "catalog" as const },
      { name: "Alpha", origin: "personal" as const },
      { name: "Team", origin: "organization" as const },
    ];

    const names = (origin: (typeof PLUGIN_ORIGINS)[number]) =>
      pluginsOfOrigin(plugins, origin).map((plugin) => plugin.name);
    expect(PLUGIN_ORIGINS.map(names)).toEqual([
      ["Notion"],
      ["Alpha", "Zed"],
      ["Team"],
    ]);
  });

  it.for([
    ["catalog", "Integration"],
    ["core", "Integration"],
    ["organization", "Organization"],
    ["personal", "Personal"],
  ] as const)("labels %s plugins %s", ([origin, label]) => {
    expect(pluginOriginLabel(origin)).toBe(label);
  });

  it("draws the first letter or digit of a name without an icon", () => {
    expect(pluginInitial("  notion")).toBe("N");
    expect(pluginInitial("ätzend")).toBe("Ä");
    expect(pluginInitial("—42 tools")).toBe("4");
    expect(pluginInitial("—")).toBe("?");
  });

  it("names the registry entry a plugin came from", () => {
    expect(
      registrySourceLabel({
        registry_name: "app.linear/linear",
        registry_version: "1.0.2",
      }),
    ).toBe("From the MCP Registry: app.linear/linear 1.0.2");
    expect(
      registrySourceLabel({ registry_name: "a/b", registry_version: "" }),
    ).toBe("From the MCP Registry: a/b");
    expect(
      registrySourceLabel({ registry_name: "", registry_version: "1" }),
    ).toBe("");
  });
});

describe("plugin categories", () => {
  it("labels every category and files uncategorized plugins under Other", () => {
    expect(PLUGIN_CATEGORIES[0]).toBe("development");
    expect(PLUGIN_CATEGORIES.at(-1)).toBe("other");
    expect(PLUGIN_CATEGORIES.map(pluginCategoryLabel)).toContain("Documents");
    expect(pluginCategoryLabel("data")).toBe("Data");
    expect(pluginCategoryLabel("")).toBe("Other");
  });

  it("groups plugins in category order, each by name, and leaves out empty groups", () => {
    const plugins = [
      { name: "Zed", category: "development" as const },
      { name: "Loose", category: "" as const },
      { name: "Sheets", category: "data" as const },
      { name: "Atom", category: "development" as const },
      { name: "Misc", category: "other" as const },
    ];

    const names = (group: { name: string }[]) => group.map(({ name }) => name);
    expect(
      pluginsByCategory(plugins).map(({ category, plugins: group }) => [
        category,
        names(group),
      ]),
    ).toEqual([
      ["development", ["Atom", "Zed"]],
      ["data", ["Sheets"]],
      ["other", ["Loose", "Misc"]],
    ]);
    expect(pluginsByCategory([])).toEqual([]);
  });
});

describe("skill files", () => {
  it("counts the files of a skill folder and their total size", () => {
    expect(skillFilesLabel([{ size: 512 }])).toBe("1 file · 512 B");
    expect(
      skillFilesLabel([
        { size: 1024 },
        { size: 2048 },
        { size: 120 * 1024 - 3072 },
      ]),
    ).toBe("3 files · 120.0 KB");
  });

  it("says nothing about a skill without files", () => {
    expect(skillFilesLabel([])).toBe("");
  });
});
