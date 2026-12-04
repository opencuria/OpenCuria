import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import {
  emptyMcpForm,
  emptyPluginForm,
} from "@opencuria/chat-core/pluginForms";
import { pluginToForm } from "@opencuria/chat-core/pluginFormPayloads";
import type { Plugin, PluginUpdateIn } from "@opencuria/chat-core/plugins";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { ResourceStore } from "../../resources";
import {
  confirmAlert,
  mockClient,
  pushedChoice,
  renderSettingsPage,
  testCredential,
  testService,
} from "../../testUtils";
import { first, prop } from "../../../ui/testing.fixtures";
import { PluginEditorPage } from "./PluginEditorPage";
import { PluginMcpPage } from "./PluginMcpPages";
import { PluginSkillPage } from "./PluginSkillPage";
import { PluginPage } from "./PluginPage";
import { PluginsPage } from "./PluginsPage";
import type { PluginDraft } from "./pluginDraft";
import { buildPluginMcpServer } from "@opencuria/chat-core/plugins.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("plugins", () => {
  const plugin = (overrides: Partial<Plugin> = {}): Plugin => ({
    id: "p1",
    name: "Browser",
    slug: "browser",
    description: "Browser automation",
    scope: "organization",
    enabled: true,
    published: true,
    organization_id: "org-1",
    is_global: false,
    org_enabled: false,
    available: false,
    editable: true,
    skills: [
      {
        id: "k1",
        name: "Basics",
        slug: "basics",
        description: "Opens and reads web pages.",
        body: "Use the browser.",
        position: 0,
      },
    ],
    mcp_servers: [
      buildPluginMcpServer({
        id: "m1",
        name: "Browser",
        slug: "browser",
        command: "npx",
        args: ["-y", "browser-mcp"],
        cwd: "/workspace",
        env: { API_TOKEN: "{{credential.api_token}}" },
      }),
    ],
    credential_requirements: [
      {
        id: "r1",
        key: "token",
        description: "",
        required: true,
        service_id: "svc-env",
        service_name: "GitHub",
        service_slug: "github",
        credential_type: "env",
        credential_id: null,
        credential_name: "",
        credential_scope: "",
      },
      {
        id: "r2",
        key: "api_token",
        description: "",
        required: true,
        service_id: "svc-api",
        service_name: "API_TOKEN (Browser)",
        service_slug: "api-token-browser",
        credential_type: "env",
        credential_id: "cred-api",
        credential_name: "Browser: API_TOKEN",
        credential_scope: "organization",
      },
    ],
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
    ...overrides,
  });
  const catalog = [
    plugin(),
    plugin({
      id: "p2",
      name: "Notes",
      scope: "personal",
      organization_id: null,
      available: true,
      skills: [],
      mcp_servers: [],
    }),
    plugin({
      id: "p3",
      name: "OpenCuria",
      scope: "builtin",
      organization_id: null,
      is_global: true,
      org_enabled: true,
      available: true,
      editable: false,
      mcp_servers: [],
    }),
  ];

  /** The form of draft "d1", which every editor test creates first. */
  function draftForm(resources: ResourceStore): PluginDraft["form"] {
    const draft = resources.get<PluginDraft>("plugin-draft:d1").data;
    if (!draft) throw new Error("No plugin draft d1.");
    return draft.form;
  }

  /** A draft as the editor pages share it. */
  function draftStore(form: PluginDraft["form"], pluginId: string | null) {
    const resources = new ResourceStore();
    resources.set<PluginDraft>("plugin-draft:d1", { pluginId, form });
    return resources;
  }
  const editorClient = (plugins: Partial<OpenCuriaClient["plugins"]> = {}) =>
    mockClient({
      credentials: {
        listServices: jest.fn(() => Promise.resolve([testService({})])),
        list: jest.fn(() =>
          Promise.resolve([
            testCredential({}),
            testCredential({
              id: "cred-team",
              name: "Team key",
              scope: "organization",
              service_id: "svc-team",
              service_name: "Team key",
            }),
          ]),
        ),
      },
      plugins: { list: jest.fn(() => Promise.resolve([])), ...plugins },
    });

  it("groups plugins by owner and lets members create their own", async () => {
    const { navigation } = renderSettingsPage(<PluginsPage />, {
      admin: false,
      client: mockClient({
        plugins: { list: jest.fn(() => Promise.resolve(catalog)) },
      }),
    });
    expect(await screen.findByText("Your plugins")).toBeTruthy();
    const titles = screen
      .getAllByTestId(/^form-section-/)
      .map((section) => prop(section, "testID"));
    expect(titles).toEqual([
      "form-section-personal",
      "form-section-organization",
      "form-section-builtin",
    ]);
    // Release for the organization is an admin setting.
    expect(
      screen.getByRole("button", {
        name: "Browser, 1 skill · 1 MCP server",
      }),
    ).toBeTruthy();
    expect(screen.queryByText(/Available|Not released/)).toBeNull();
    fireEvent.press(screen.getByTestId("new-plugin"));
    expect(navigation.push).toHaveBeenCalledWith(
      expect.stringMatching(/^plugin-editor:/),
    );
  });

  it("releases a plugin, shows its contents, opens a credential and deletes it", async () => {
    const setActive = jest.fn(() =>
      Promise.resolve(plugin({ org_enabled: true, available: true })),
    );
    const remove = jest.fn(() => Promise.resolve());
    const { navigation, environment } = renderSettingsPage(
      <PluginPage pluginId="p1" />,
      {
        client: mockClient({
          plugins: {
            list: jest.fn(() => Promise.resolve([plugin()])),
            setActive,
            delete: remove,
          },
        }),
      },
    );
    fireEvent.press(
      await screen.findByRole("switch", {
        name: "Available in this organization",
      }),
    );
    await waitFor(() => {
      expect(setActive).toHaveBeenCalledWith("p1", true);
    });
    await waitFor(() => {
      expect(environment.refreshWorkspaces).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect(screen.getByTestId("edit-plugin")).toBeEnabled();
    });
    expect(screen.getByText("Browser automation")).toBeTruthy();
    expect(
      screen.getByRole("link", { name: "Basics, Opens and reads web pages." }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", {
        name: "Browser, Command · npx -y browser-mcp · 1 secret",
      }),
    ).toBeTruthy();
    fireEvent.press(
      screen.getByRole("button", {
        name: "GitHub, Required · ENV · Each workspace adds its own",
      }),
    );
    expect(navigation.push).toHaveBeenCalledWith("credential-new:svc-env");
    // The plugin brings this credential itself: nothing to add.
    expect(screen.getByText("API_TOKEN (Browser)")).toBeTruthy();
    expect(screen.getByText("Uses “Browser: API_TOKEN”")).toBeTruthy();
    fireEvent.press(screen.getByTestId("edit-plugin"));
    expect(navigation.push).toHaveBeenCalledWith(
      expect.stringMatching(/^plugin-editor:/),
    );
    const alert = confirmAlert("Delete");
    fireEvent.press(screen.getByRole("button", { name: "Delete plugin" }));
    await alert.press();
    expect(remove).toHaveBeenCalledWith("p1");
  });

  it("shows members a built-in plugin without release or editing", async () => {
    renderSettingsPage(<PluginPage pluginId="p3" />, {
      admin: false,
      client: mockClient({
        plugins: { list: jest.fn(() => Promise.resolve(catalog)) },
      }),
    });
    expect(await screen.findByText("Skills")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByTestId("edit-plugin")).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete plugin" })).toBeNull();
  });

  it("creates a personal plugin as a member, without the sharing choice", async () => {
    const create = jest.fn(() => Promise.resolve(plugin({ id: "p9" })));
    const resources = draftStore(emptyPluginForm(), null);
    const client = editorClient({ create });
    const newPlugin = renderSettingsPage(<PluginEditorPage draftKey="d1" />, {
      admin: false,
      client,
      environment: { resources },
    });
    expect(screen.queryByText("Available to")).toBeNull();
    expect(screen.getByText("Enter a plugin name.")).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText("Name"), "Notes");
    fireEvent.press(screen.getByRole("button", { name: "Add skill" }));
    const uid = first(draftForm(resources).skills).uid;
    expect(newPlugin.navigation.push).toHaveBeenCalledWith(
      `plugin-skill:d1:${uid}`,
    );
    newPlugin.unmount();

    const skill = renderSettingsPage(
      <PluginSkillPage draftKey="d1" uid={uid} />,
      {
        admin: false,
        client,
        environment: { resources },
      },
    );
    expect(
      screen.getByText("Enter a name. Write its instructions."),
    ).toBeTruthy();
    // A pasted SKILL.md fills in the name and description.
    fireEvent.changeText(
      screen.getByLabelText("Instructions"),
      "---\nname: meeting-notes\ndescription: Summarizes meetings.\n---\nWrite short notes.",
    );
    expect(screen.getByDisplayValue("Meeting notes")).toBeTruthy();
    expect(screen.getByDisplayValue("Summarizes meetings.")).toBeTruthy();
    expect(screen.getByDisplayValue("Write short notes.")).toBeTruthy();
    expect(
      screen.getByText(
        "Agents see the description and load the instructions when a task matches it.",
      ),
    ).toBeTruthy();
    skill.unmount();

    const editor = renderSettingsPage(<PluginEditorPage draftKey="d1" />, {
      admin: false,
      client,
      environment: { resources },
    });
    expect(
      screen.getByRole("link", {
        name: "Meeting notes, Summarizes meetings.",
      }),
    ).toBeTruthy();
    const save = screen.getByTestId("save-plugin");
    await waitFor(() => {
      expect(save).toBeEnabled();
    });
    fireEvent.press(save);
    await waitFor(() => {
      expect(create).toHaveBeenCalled();
    });
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "Notes",
        scope: "personal",
        skills: [
          expect.objectContaining({
            name: "Meeting notes",
            description: "Summarizes meetings.",
            body: "Write short notes.",
          }),
        ],
      }),
    );
    await waitFor(() => {
      expect(editor.navigation.replace).toHaveBeenCalledWith("plugin:p9");
    });
    expect(editor.environment.refreshWorkspaces).toHaveBeenCalled();
  });

  it("lets admins share a new plugin with the organization", async () => {
    const create = jest.fn(() => Promise.resolve(plugin({ id: "p9" })));
    renderSettingsPage(<PluginEditorPage draftKey="d1" />, {
      client: editorClient({ create }),
      environment: {
        resources: draftStore({ ...emptyPluginForm(), name: "Team" }, null),
      },
    });
    fireEvent.press(
      screen.getByRole("button", { name: "Everyone in the organization" }),
    );
    expect(
      screen.getByText("Members can use it once you make it available."),
    ).toBeTruthy();
    const save = screen.getByTestId("save-plugin");
    await waitFor(() => {
      expect(save).toBeEnabled();
    });
    fireEvent.press(save);
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith(
        expect.objectContaining({ name: "Team", scope: "organization" }),
      );
    });
  });

  it("saves an edited plugin and keeps saved secrets", async () => {
    const update = jest.fn(() => Promise.resolve(plugin()));
    const resources = draftStore(pluginToForm(plugin()), "p1");
    const client = editorClient({ update });
    const uid = first(draftForm(resources).mcps).uid;
    const server = renderSettingsPage(
      <PluginMcpPage draftKey="d1" uid={uid} />,
      { client, environment: { resources } },
    );
    // One command line; no timeouts, working directory or desktop.
    expect(screen.getByLabelText("Command line")).toHaveProp(
      "value",
      "npx -y browser-mcp",
    );
    expect(screen.queryByText(/timeout/i)).toBeNull();
    expect(screen.queryByLabelText("Working directory")).toBeNull();
    expect(screen.queryByPlaceholderText(/Playwright/)).toBeNull();
    expect(
      screen.getByText("Runs inside the workspace, e.g. npx -y <package>."),
    ).toBeTruthy();
    expect(screen.getByText("Environment variables")).toBeTruthy();
    expect(
      screen.getByPlaceholderText("Saved · Browser: API_TOKEN"),
    ).toBeTruthy();
    fireEvent.changeText(
      screen.getByLabelText("Command line"),
      "npx -y browser-mcp --headless",
    );
    server.unmount();

    const { navigation } = renderSettingsPage(
      <PluginEditorPage draftKey="d1" />,
      { client, environment: { resources } },
    );
    expect(screen.queryByText("Available to")).toBeNull();
    const save = screen.getByTestId("save-plugin");
    await waitFor(() => {
      expect(save).toBeEnabled();
    });
    fireEvent.press(save);
    await waitFor(() => {
      expect(update).toHaveBeenCalled();
    });
    const payload = (update.mock.calls[0] as unknown[])[1] as PluginUpdateIn;
    expect(payload.mcp_servers?.[0]).toMatchObject({
      id: "m1",
      transport: "stdio",
      command: "npx",
      args: ["-y", "browser-mcp", "--headless"],
      env: { API_TOKEN: "{{credential.api_token}}" },
    });
    // The saved secret keeps its credential; no value is sent again.
    expect(payload.credential_requirements).toEqual([
      {
        key: "api_token",
        required: true,
        service_id: "svc-api",
        credential_id: "cred-api",
      },
      {
        key: "token",
        description: "",
        required: true,
        service_id: "svc-env",
        credential_id: null,
      },
    ]);
    await waitFor(() => {
      expect(navigation.pop).toHaveBeenCalled();
    });
  });

  it("edits a URL server's headers and marks secret names", async () => {
    const mcp = emptyMcpForm();
    const resources = draftStore(
      { ...emptyPluginForm(), name: "Docs", mcps: [mcp] },
      null,
    );
    const { navigation } = renderSettingsPage(
      <PluginMcpPage draftKey="d1" uid={mcp.uid} />,
      {
        client: editorClient(),
        environment: { resources },
      },
    );
    fireEvent.press(screen.getByRole("radio", { name: "URL" }));
    expect(screen.queryByLabelText("Command line")).toBeNull();
    fireEvent.changeText(
      screen.getByLabelText("Server URL"),
      "https://docs.example/sse",
    );
    fireEvent.press(screen.getByRole("button", { name: "SSE" }));
    // Sign-in needs an OAuth credential requirement.
    expect(screen.queryByText("Sign-in")).toBeNull();
    expect(screen.getByText("Headers")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Add header" }));
    fireEvent.changeText(screen.getByLabelText("Header 1 name"), "X-Api-Key");
    expect(screen.getByRole("switch", { name: "Secret" })).toBeChecked();
    fireEvent.changeText(screen.getByLabelText("Header 1 value"), "s3cret");
    let saved = first(draftForm(resources).mcps);
    expect(saved).toMatchObject({
      kind: "url",
      url: "https://docs.example/sse",
      transport: "sse",
      variables: [
        expect.objectContaining({
          key: "X-Api-Key",
          value: "s3cret",
          secret: true,
        }),
      ],
    });

    // A secret can use an existing credential instead of a value.
    fireEvent.press(
      await screen.findByRole("button", { name: "Comes from, Entered value" }),
    );
    const choice = pushedChoice(navigation);
    expect(
      choice.groups.flatMap((group) => group.options).map((o) => o.label),
    ).toEqual([
      "Enter a value",
      "Each workspace adds its own",
      "GitHub token",
      "Team key",
    ]);
    act(() => {
      choice.onSelect("cred-team");
    });
    saved = first(draftForm(resources).mcps);
    expect(saved.variables[0]).toMatchObject({
      source: "credential",
      value: "",
      credentialId: "cred-team",
      serviceId: "svc-team",
    });
    expect(screen.queryByLabelText("Header 1 value")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Comes from, Team key" }),
    ).toBeTruthy();
  });
});
