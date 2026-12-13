import { act, fireEvent, screen } from "@testing-library/react-native";
import {
  emptyMcpForm,
  emptyPluginForm,
} from "@opencuria/chat-core/pluginForms";
import { pushedChoice, renderSettingsPage } from "../../testUtils";
import { first } from "../../../ui/testing.fixtures";
import { PluginMcpPage } from "./PluginMcpPages";
import { draftForm, draftStore, editorClient } from "./plugins.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("plugins", () => {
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
