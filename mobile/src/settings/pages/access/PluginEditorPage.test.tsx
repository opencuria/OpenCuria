import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { emptyPluginForm } from "@opencuria/chat-core/pluginForms";
import { pluginToForm } from "@opencuria/chat-core/pluginFormPayloads";
import type { PluginUpdateIn } from "@opencuria/chat-core/plugins";
import { renderSettingsPage } from "../../testUtils";
import { first } from "../../../ui/testing.fixtures";
import { PluginEditorPage } from "./PluginEditorPage";
import { PluginMcpPage } from "./PluginMcpPages";
import { PluginSkillPage } from "./PluginSkillPage";
import {
  draftForm,
  draftStore,
  editorClient,
  plugin,
} from "./plugins.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("plugins", () => {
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
});
