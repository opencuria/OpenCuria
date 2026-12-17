import { describe, expect, it } from "vitest";
import {
  emptyMcpForm,
  emptyRequirementForm,
  emptySettingForm,
  emptySkillForm,
  emptyVariableRow,
  setMcpAuthentication,
  setMcpOAuthRequirement,
  setRequirementService,
  updateEntry,
} from "../src/pluginForms";
import {
  entryErrors,
  generalErrors,
  mcpLabel,
  requirementLabel,
  settingLabel,
  skillLabel,
  validatePluginForm,
} from "../src/pluginFormValidation";
import { itemAt } from "../src/lists";
import { credentialService, pluginForm } from "./pluginForms.fixtures";

describe("labels", () => {
  it("names entries by name or by position", () => {
    expect(skillLabel(1)).toBe("Skill #2");
    expect(mcpLabel({ ...emptyMcpForm(), name: " Git " }, 0)).toBe(
      'MCP server "Git"',
    );
    expect(mcpLabel(emptyMcpForm(), 2)).toBe("MCP server #3");
    expect(
      requirementLabel({ ...emptyRequirementForm(), reqKey: "k" }, 0),
    ).toBe('Requirement "k"');
    expect(requirementLabel(emptyRequirementForm(), 0)).toBe("Requirement #1");
    expect(settingLabel(0)).toBe("Setting #1");
  });
});

describe("validation", () => {
  it("accepts a complete form", () => {
    expect(
      validatePluginForm(
        pluginForm({
          skills: [{ ...emptySkillForm(), name: "Review", body: "Look." }],
          mcps: [
            {
              ...emptyMcpForm("command"),
              name: "Cmd",
              commandLine: "npx -y pkg",
              variables: [emptyVariableRow("MODE", "fast")],
            },
          ],
        }),
      ),
    ).toEqual([]);
  });

  it("requires names, instructions, a command or URL and secret values", () => {
    const errors = validatePluginForm(
      pluginForm({
        name: "",
        skills: [emptySkillForm()],
        mcps: [
          { ...emptyMcpForm("command"), name: "Cmd" },
          { ...emptyMcpForm("url"), name: "Web", url: "ftp://x" },
          {
            ...emptyMcpForm("command"),
            name: "Secret",
            commandLine: "npx a",
            variables: [{ ...emptyVariableRow("TOKEN"), secret: true }],
          },
        ],
      }),
    );
    expect(generalErrors(errors)).toEqual(["Enter a plugin name."]);
    expect(entryErrors(errors, skillLabel(0))).toEqual([
      "Enter a name.",
      "Write its instructions.",
    ]);
    expect(entryErrors(errors, 'MCP server "Cmd"')).toEqual([
      "Enter the command that starts the server.",
    ]);
    expect(entryErrors(errors, 'MCP server "Web"')).toEqual([
      "Enter an http(s) URL.",
    ]);
    expect(entryErrors(errors, 'MCP server "Secret"')).toEqual([
      'Enter the secret value of "TOKEN".',
    ]);
  });

  it("takes a skill's name from its frontmatter", () => {
    const skill = {
      ...emptySkillForm(),
      body: "---\nname: review\n---\nLook.",
    };
    expect(validatePluginForm(pluginForm({ skills: [skill] }))).toEqual([]);
    const onlyFrontmatter = { ...skill, body: "---\nname: review\n---\n" };
    expect(
      entryErrors(
        validatePluginForm(pluginForm({ skills: [onlyFrontmatter] })),
        skillLabel(0),
      ),
    ).toEqual(["Write its instructions."]);
  });

  it("rejects names without letters and oversized fields", () => {
    const errors = validatePluginForm(
      pluginForm({
        name: "!!!",
        description: "d".repeat(10001),
        skills: [
          {
            ...emptySkillForm(),
            name: "???",
            description: "x".repeat(1025),
            body: "b",
          },
        ],
      }),
    );
    expect(generalErrors(errors)).toEqual([
      "The plugin name needs letters or digits.",
      "The plugin description is too long.",
    ]);
    expect(entryErrors(errors, skillLabel(0))).toEqual([
      "The name needs letters or digits.",
      "The description must be at most 1024 characters.",
    ]);
    expect(
      generalErrors(validatePluginForm(pluginForm({ name: "n".repeat(256) }))),
    ).toEqual(["The plugin name is too long."]);
  });

  it("rejects shell syntax, bad names, duplicates and unknown credentials", () => {
    const errors = validatePluginForm(
      pluginForm({
        mcps: [
          { ...emptyMcpForm("command"), name: "A", commandLine: "$(evil) x" },
          {
            ...emptyMcpForm("command"),
            name: "a",
            commandLine: "npx b",
            variables: [
              emptyVariableRow("BAD-NAME", "x"),
              emptyVariableRow("REF", "{{credential.missing}}"),
              emptyVariableRow("TPL", "{{other}}"),
            ],
          },
        ],
      }),
    );
    expect(entryErrors(errors, 'MCP server "A"')[0]).toMatch(/shell syntax/);
    const second = entryErrors(errors, 'MCP server "a"');
    expect(second).toContain("Another MCP server has the same name.");
    expect(second).toContain('"BAD-NAME" is not a valid variable name.');
    expect(
      second.some((error) => error.includes('unknown credential "missing"')),
    ).toBe(true);
    expect(
      second.some((error) => error.includes("unsupported placeholder")),
    ).toBe(true);
  });

  it("checks commands, URLs and headers of servers", () => {
    const longArgs = Array.from({ length: 65 }, () => "x").join(" ");
    const errors = validatePluginForm(
      pluginForm({
        mcps: [
          { ...emptyMcpForm("command"), name: "Q", commandLine: 'a "b' },
          {
            ...emptyMcpForm("command"),
            name: "L",
            commandLine: `p ${longArgs}`,
          },
          {
            ...emptyMcpForm("url"),
            name: "U",
            url: "https://user:pw@example.com/mcp",
          },
          { ...emptyMcpForm("url"), name: "F", url: "https://x.dev/#top" },
          { ...emptyMcpForm("url"), name: "B", url: "https://[bad" },
          {
            ...emptyMcpForm("url"),
            name: "H",
            url: `https://x.dev/${"p".repeat(2048)}`,
            variables: [
              emptyVariableRow("X-Team", "a"),
              emptyVariableRow("x-team", "b"),
              emptyVariableRow("Bad Header", "c"),
              emptyVariableRow("", "value without a name"),
              emptyVariableRow("", ""),
            ],
          },
        ],
      }),
    );
    expect(entryErrors(errors, 'MCP server "Q"')[0]).toMatch(/Unterminated/);
    expect(entryErrors(errors, 'MCP server "L"')).toEqual([
      "The command is too long.",
    ]);
    expect(entryErrors(errors, 'MCP server "U"')).toEqual([
      "The URL must not contain a user name or #fragment.",
    ]);
    expect(entryErrors(errors, 'MCP server "F"')).toEqual([
      "The URL must not contain a user name or #fragment.",
    ]);
    expect(entryErrors(errors, 'MCP server "B"')).toEqual([
      "The URL is not valid.",
    ]);
    expect(entryErrors(errors, 'MCP server "H"')).toEqual([
      "The URL is too long.",
      '"x-team" is set twice.',
      '"Bad Header" is not a valid header name.',
      "A header needs a name.",
    ]);
  });

  it("keeps DISPLAY and XAUTHORITY to the managed desktop", () => {
    const server = {
      ...emptyMcpForm("command"),
      name: "Desk",
      commandLine: "app",
      variables: [emptyVariableRow("DISPLAY", ":1")],
    };
    const label = 'MCP server "Desk"';
    expect(
      entryErrors(
        validatePluginForm(
          pluginForm({ mcps: [{ ...server, desktop: "first_tool" }] }),
        ),
        label,
      ),
    ).toEqual(["The managed desktop sets DISPLAY itself."]);
    expect(validatePluginForm(pluginForm({ mcps: [server] }))).toEqual([]);
  });

  it("asks for the credential of a secret that links one", () => {
    const errors = validatePluginForm(
      pluginForm({
        mcps: [
          {
            ...emptyMcpForm("command"),
            name: "C",
            commandLine: "npx a",
            variables: [
              {
                ...emptyVariableRow("API_KEY"),
                source: "credential",
              },
              { ...emptyVariableRow("OTHER_TOKEN"), source: "per_user" },
              { ...emptyVariableRow("LONG", "v".repeat(4097)), secret: false },
            ],
          },
        ],
      }),
    );
    expect(entryErrors(errors, 'MCP server "C"')).toEqual([
      'Choose the credential for "API_KEY".',
      'The value of "LONG" is too long.',
    ]);
  });

  it("checks requirement keys, services and their availability", () => {
    const errors = validatePluginForm(
      pluginForm({
        availableServices: [credentialService({ id: "svc-a" })],
        requirements: [
          { ...emptyRequirementForm(), reqKey: "", serviceId: "svc-a" },
          { ...emptyRequirementForm(), reqKey: "bad key!", serviceId: "svc-a" },
          { ...emptyRequirementForm(), reqKey: "dup", serviceId: "svc-a" },
          {
            ...emptyRequirementForm(),
            reqKey: "dup",
            serviceId: "svc-gone",
            description: "d".repeat(2001),
          },
          { ...emptyRequirementForm(), reqKey: "free" },
        ],
      }),
    );
    expect(entryErrors(errors, "Requirement #1")).toEqual(["Enter a key."]);
    expect(entryErrors(errors, 'Requirement "bad key!"')).toEqual([
      "Use letters, digits, dashes or underscores.",
      "The credential service is used twice.",
    ]);
    expect(entryErrors(errors, 'Requirement "dup"')).toEqual([
      "The credential service is used twice.",
      "The key is used twice.",
      "The description is too long.",
      "The credential service is not available here.",
    ]);
    expect(entryErrors(errors, 'Requirement "free"')).toEqual([
      "Choose a credential service.",
    ]);
  });

  it("checks OAuth servers against their required MCP OAuth service", () => {
    const oauth = credentialService({
      id: "oauth",
      name: "Notion OAuth",
      credential_type: "mcp_oauth",
      oauth_server_url: "https://mcp.notion.com/mcp",
    });
    let model = pluginForm({
      requirements: [emptyRequirementForm()],
      mcps: [{ ...emptyMcpForm("url"), name: "Notion" }],
    });
    model = setRequirementService(
      model,
      itemAt(model.requirements, 0).uid,
      oauth,
    );
    expect(model.requirements[0]).toMatchObject({
      reqKey: "notion_oauth",
      credentialType: "mcp_oauth",
    });
    model = setMcpAuthentication(model, itemAt(model.mcps, 0).uid, "oauth");
    model = setMcpOAuthRequirement(
      model,
      itemAt(model.mcps, 0).uid,
      "notion_oauth",
      [oauth],
    );
    expect(itemAt(model.mcps, 0).url).toBe("https://mcp.notion.com/mcp");
    expect(
      validatePluginForm({ ...model, availableServices: [oauth] }),
    ).toEqual([]);
    const drifted = updateEntry(
      model,
      "mcps",
      itemAt(model.mcps, 0).uid,
      (mcp) => ({
        ...mcp,
        url: "https://elsewhere.example/mcp",
      }),
    );
    expect(
      validatePluginForm({ ...drifted, availableServices: [oauth] }).join(" "),
    ).toMatch(/must be https:\/\/mcp.notion.com\/mcp/);
    const off = setMcpAuthentication(model, itemAt(model.mcps, 0).uid, "none");
    expect(itemAt(off.mcps, 0).oauthRequirementKey).toBe("");
  });

  it("refuses sign-in on command servers and optional OAuth credentials", () => {
    const errors = validatePluginForm(
      pluginForm({
        requirements: [
          {
            ...emptyRequirementForm(),
            reqKey: "oauth",
            serviceId: "svc-o",
            credentialType: "mcp_oauth",
            required: false,
          },
        ],
        mcps: [
          {
            ...emptyMcpForm("command"),
            name: "Cmd",
            commandLine: "npx a",
            authType: "oauth",
            oauthRequirementKey: "oauth",
            variables: [emptyVariableRow("Authorization", "")],
          },
        ],
      }),
    );
    expect(entryErrors(errors, 'MCP server "Cmd"')).toEqual([
      'Enter the secret value of "Authorization".',
      "Sign-in manages the Authorization header.",
      "Sign-in is only available for URL servers.",
      "Choose the OAuth credential to sign in with.",
    ]);
    expect(entryErrors(errors, 'Requirement "oauth"')).toEqual([
      "OAuth credentials must be required.",
    ]);
  });
});

describe("settings", () => {
  const setting = (key: string, overrides = {}) => ({
    ...emptySettingForm(),
    key,
    ...overrides,
  });
  const server = (url: string, value = "") => ({
    ...emptyMcpForm("url"),
    name: "Wiki",
    url,
    variables: value ? [emptyVariableRow("X-Site", value)] : [],
  });

  it("accepts settings the servers use as {{setting.KEY}}", () => {
    expect(
      validatePluginForm(
        pluginForm({
          settings: [
            setting("site_url", { type: "url" }),
            setting("region", { type: "select", options: ["", " eu "] }),
          ],
          mcps: [
            server(
              "https://{{setting.region}}.example.com/mcp",
              "{{ setting.site_url }}/{{setting.region}}",
            ),
          ],
        }),
      ),
    ).toEqual([]);
  });

  it("checks keys, duplicates, choices and the keys servers use", () => {
    const errors = validatePluginForm(
      pluginForm({
        settings: [
          setting("Region"),
          setting("site"),
          setting(" site "),
          setting("mode", { type: "select", options: [" ", ""] }),
        ],
        mcps: [
          server(
            "https://{{setting.team}}.example.com/mcp",
            "{{setting.team}}",
          ),
        ],
      }),
    );

    expect(entryErrors(errors, settingLabel(0))).toEqual([
      "The key must start with a letter and use lowercase letters, digits and underscores.",
    ]);
    expect(entryErrors(errors, settingLabel(1))).toEqual([]);
    expect(entryErrors(errors, settingLabel(2))).toEqual([
      '"site" is used twice.',
    ]);
    expect(entryErrors(errors, settingLabel(3))).toEqual(["Add the choices."]);
    // Each unknown key is named once, among the errors of no entry.
    expect(generalErrors(errors)).toEqual([
      "{{setting.team}} is used but no setting has that key.",
    ]);
  });

  it("still refuses other placeholders in values", () => {
    expect(
      entryErrors(
        validatePluginForm(
          pluginForm({
            settings: [setting("site")],
            mcps: [server("https://x.example", "{{setting.site}}{{env.HOME}}")],
          }),
        ),
        'MCP server "Wiki"',
      ),
    ).toEqual([
      '"X-Site" contains an unsupported placeholder (only {{credential.KEY}}).',
    ]);
  });

  it("validates a form that keeps the stored settings", () => {
    expect(
      validatePluginForm(
        pluginForm({
          settings: undefined,
          mcps: [server("https://x.example")],
        }),
      ),
    ).toEqual([]);
  });
});
