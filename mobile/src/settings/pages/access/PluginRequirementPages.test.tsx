import { act, fireEvent, screen } from "@testing-library/react-native";
import {
  emptyPluginForm,
  emptyRequirementForm,
  type PluginRequirementForm,
} from "@opencuria/chat-core/pluginForms";
import { first } from "../../../ui/testing.fixtures";
import {
  mockClient,
  pushedChoice,
  renderSettingsPage,
  testService,
} from "../../testUtils";
import {
  PluginRequirementPage,
  PluginRequirementsPage,
} from "./PluginRequirementPages";
import { draftForm, draftStore, editorClient } from "./plugins.fixtures";

function requirementPage(
  requirement: PluginRequirementForm = emptyRequirementForm(),
  scope: "personal" | "organization" = "personal",
) {
  const resources = draftStore(
    { ...emptyPluginForm(scope), name: "Docs", requirements: [requirement] },
    null,
  );
  const view = renderSettingsPage(
    <PluginRequirementPage draftKey="d1" uid={requirement.uid} />,
    { client: editorClient(), environment: { resources } },
  );
  return { ...view, resources, requirement };
}
const settle = () => act(() => Promise.resolve());
const optionLabels = (group: { options: { label: string }[] }) =>
  group.options.map((option) => option.label);

describe("PluginRequirementsPage", () => {
  it("lists the requirements with their service or first problem and adds one", async () => {
    const named = {
      ...emptyRequirementForm(),
      reqKey: "github",
      serviceId: "svc-env",
      required: false,
    };
    const unnamed = emptyRequirementForm();
    const resources = draftStore(
      { ...emptyPluginForm(), name: "Docs", requirements: [named, unnamed] },
      null,
    );
    const { navigation } = renderSettingsPage(
      <PluginRequirementsPage draftKey="d1" />,
      { client: editorClient(), environment: { resources } },
    );
    await settle();
    expect(
      screen.getByRole("link", { name: "github, GitHub · Optional" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("link", {
        name: "Requirement #2, Enter a key.",
      }),
    ).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Add credential" }));
    const added = draftForm(resources).requirements.at(-1);
    expect(navigation.push).toHaveBeenCalledWith(
      `plugin-requirement:d1:${added?.uid ?? ""}`,
    );
    expect(draftForm(resources).requirements).toHaveLength(3);
  });

  it("explains a draft that is gone", async () => {
    renderSettingsPage(<PluginRequirementsPage draftKey="gone" />, {
      client: editorClient(),
    });
    await settle();
    expect(screen.getByText("Draft unavailable")).toBeTruthy();
  });
});

describe("PluginRequirementPage", () => {
  it("picks a service, which names an empty key, and edits the details", async () => {
    const { navigation, resources } = requirementPage();
    await settle();
    fireEvent.press(
      screen.getByRole("button", { name: "Credential service, Choose" }),
    );
    const choice = pushedChoice(navigation);
    expect(choice.groups[0]?.options).toEqual([
      { value: "svc-env", label: "GitHub", subtitle: "Environment variable" },
    ]);
    act(() => {
      choice.onSelect("svc-env");
    });
    expect(first(draftForm(resources).requirements)).toMatchObject({
      serviceId: "svc-env",
      reqKey: "github",
    });
    expect(
      screen.getByText("Use it in values as {{credential.github}}."),
    ).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText("Description"), "Repo access");
    fireEvent.press(screen.getByRole("switch", { name: "Required" }));
    expect(first(draftForm(resources).requirements)).toMatchObject({
      description: "Repo access",
      required: false,
    });
  });

  it("offers global services and the organization's own only", async () => {
    const requirement = emptyRequirementForm();
    const resources = draftStore(
      { ...emptyPluginForm(), name: "Docs", requirements: [requirement] },
      null,
    );
    const { navigation } = renderSettingsPage(
      <PluginRequirementPage draftKey="d1" uid={requirement.uid} />,
      {
        client: mockClient({
          credentials: {
            list: jest.fn(() => Promise.resolve([])),
            listServices: jest.fn(() =>
              Promise.resolve([
                testService({}),
                testService({
                  id: "svc-own",
                  name: "Own",
                  organization_id: "org-1",
                }),
                testService({
                  id: "svc-x",
                  name: "Elsewhere",
                  organization_id: "org-9",
                }),
              ]),
            ),
          },
          plugins: { list: jest.fn(() => Promise.resolve([])) },
        }),
        environment: { resources },
      },
    );
    await settle();
    fireEvent.press(
      screen.getByRole("button", { name: "Credential service, Choose" }),
    );
    expect(pushedChoice(navigation).groups.map(optionLabels)).toEqual([
      ["GitHub", "Own"],
    ]);
  });

  it("lets the plugin always use one of the service's credentials", async () => {
    const { navigation, resources } = requirementPage({
      ...emptyRequirementForm(),
      reqKey: "github",
      serviceId: "svc-env",
    });
    await settle();
    fireEvent.press(
      screen.getByRole("button", {
        name: "Credential, Each workspace adds its own",
      }),
    );
    const choice = pushedChoice(navigation);
    expect(choice.groups.map(optionLabels)).toEqual([
      ["Each workspace adds its own"],
      ["GitHub token"],
    ]);
    act(() => {
      choice.onSelect("cred-1");
    });
    expect(first(draftForm(resources).requirements).credentialId).toBe(
      "cred-1",
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Credential, GitHub token" }),
    );
    act(() => {
      pushedChoice(navigation, 1).onSelect(":each-workspace");
    });
    expect(first(draftForm(resources).requirements).credentialId).toBe("");
  });

  it("chooses a credential only once a service is chosen", async () => {
    requirementPage();
    await settle();
    expect(
      screen.getByText("Credential: Each workspace adds its own"),
    ).toBeTruthy();
    expect(
      screen.getByText("Enter a key. Choose a credential service."),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Credential, / })).toBeNull();
  });

  it("removes the requirement and goes back", async () => {
    const { navigation, resources } = requirementPage();
    await settle();
    fireEvent.press(screen.getByRole("button", { name: "Remove requirement" }));
    expect(navigation.pop).toHaveBeenCalled();
    expect(draftForm(resources).requirements).toEqual([]);
  });

  it("says a removed requirement is gone", async () => {
    const resources = draftStore(
      { ...emptyPluginForm(), requirements: [] },
      null,
    );
    renderSettingsPage(<PluginRequirementPage draftKey="d1" uid="gone" />, {
      client: editorClient(),
      environment: { resources },
    });
    await settle();
    expect(screen.getByText("Removed")).toBeTruthy();
  });
});
