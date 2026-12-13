import { describe, expect, it } from "vitest";
import {
  emptyMcpForm,
  emptyRequirementForm,
  emptyVariableRow,
  joinCommandLine,
  keepUsableCredentials,
  splitCommandLine,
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
