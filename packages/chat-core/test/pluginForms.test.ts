import { describe, expect, it } from "vitest";
import {
  emptyMcpForm,
  emptyPluginForm,
  emptyRequirementForm,
  emptySettingForm,
  emptySetupForm,
  emptyVariableRow,
  joinCommandLine,
  keepUsableCredentials,
  removeEntry,
  splitCommandLine,
  updateEntry,
} from "../src/pluginForms";
import { itemAt } from "../src/lists";
import { pluginForm } from "./pluginForms.fixtures";

describe("command lines", () => {
  it("splits like a shell without expansion and joins back", () => {
    const argv = splitCommandLine(
      `npx -y @acme/mcp --root "/my dir" --name='x y' a\\ b`,
    );
    expect(argv).toEqual([
      "npx",
      "-y",
      "@acme/mcp",
      "--root",
      "/my dir",
      "--name=x y",
      "a b",
    ]);
    expect(splitCommandLine(joinCommandLine(argv))).toEqual(argv);
    expect(() => splitCommandLine(`npx "oops`)).toThrow(/Unterminated/);
    expect(splitCommandLine("$HOME;rm")).toEqual(["$HOME;rm"]);
  });
});

describe("plugin credentials", () => {
  it("drops credentials an organization plugin cannot use", () => {
    const start = pluginForm({
      scope: "organization",
      mcps: [
        {
          ...emptyMcpForm("command"),
          name: "Cmd",
          commandLine: "npx pkg",
          variables: [
            {
              ...emptyVariableRow("API_KEY"),
              source: "credential",
              credentialId: "mine",
              credentialName: "Mine",
              serviceId: "svc-personal",
            },
            {
              ...emptyVariableRow("TEAM_KEY"),
              source: "credential",
              credentialId: "team",
              credentialName: "Team",
              serviceId: "svc-team",
            },
          ],
        },
      ],
      requirements: [{ ...emptyRequirementForm(), credentialId: "mine" }],
    });
    const next = keepUsableCredentials(start, (id) => id === "team");
    expect(
      itemAt(next.mcps, 0).variables.map((row) => [
        row.source,
        row.credentialId,
        row.serviceId,
      ]),
    ).toEqual([
      ["value", "", ""],
      ["credential", "team", "svc-team"],
    ]);
    expect(itemAt(next.requirements, 0).credentialId).toBe("");
  });
});

describe("plugin settings and setup", () => {
  it("starts a new plugin uncategorized, without settings and with an empty setup", () => {
    const form = emptyPluginForm();
    expect([form.category, form.settings]).toEqual(["", []]);
    expect(form.setup).toEqual({
      linux: "",
      windows: "",
      timeoutSeconds: 900,
    });
    expect(emptySetupForm()).not.toBe(emptySetupForm());
  });

  it("starts a setting as an optional text without a key", () => {
    const first = emptySettingForm();
    expect(first).toMatchObject({
      key: "",
      label: "",
      type: "text",
      required: false,
      defaultValue: "",
      options: [],
    });
    expect(first.uid).toMatch(/^setting-/);
    expect(emptySettingForm().uid).not.toBe(first.uid);
  });

  it("updates and removes settings by uid", () => {
    const region = { ...emptySettingForm(), key: "region" };
    const site = { ...emptySettingForm(), key: "site" };
    const form = pluginForm({ settings: [region, site] });

    const updated = updateEntry(form, "settings", site.uid, (entry) => ({
      ...entry,
      required: true,
    }));
    expect(updated.settings?.map((entry) => entry.required)).toEqual([
      false,
      true,
    ]);
    expect(
      removeEntry(updated, "settings", region.uid).settings?.map(
        (entry) => entry.key,
      ),
    ).toEqual(["site"]);
  });

  it("treats settings a stored plugin keeps as an empty list", () => {
    const form = pluginForm({ settings: undefined });
    expect(
      updateEntry(form, "settings", "x", (entry) => entry).settings,
    ).toEqual([]);
    expect(removeEntry(form, "settings", "x").settings).toEqual([]);
  });
});
