import { act, fireEvent, screen } from "@testing-library/react-native";
import {
  emptyPluginForm,
  emptySkillForm,
} from "@opencuria/chat-core/pluginForms";
import { renderSettingsPage } from "../../testUtils";
import { first } from "../../../ui/testing.fixtures";
import { PluginSkillPage } from "./PluginSkillPage";
import { draftForm, draftStore, editorClient } from "./plugins.fixtures";

/** Lets the credential services the validation reads arrive. */
const settle = () => act(() => Promise.resolve());

function skillPage(skill = emptySkillForm()) {
  const resources = draftStore(
    { ...emptyPluginForm(), name: "Docs", skills: [skill] },
    null,
  );
  const view = renderSettingsPage(
    <PluginSkillPage draftKey="d1" uid={skill.uid} />,
    { client: editorClient(), environment: { resources } },
  );
  return { ...view, resources, skill };
}

describe("PluginSkillPage", () => {
  it("edits a skill's name, description and instructions in the draft", async () => {
    const { resources } = skillPage();
    await settle();
    fireEvent.changeText(screen.getByLabelText("Name"), "Release notes");
    fireEvent.changeText(screen.getByLabelText("Description"), "Writes them.");
    fireEvent.changeText(
      screen.getByLabelText("Instructions"),
      "--- \nKeep it short.",
    );
    expect(first(draftForm(resources).skills)).toMatchObject({
      name: "Release notes",
      description: "Writes them.",
      body: "--- \nKeep it short.",
    });
    expect(screen.getByText("Release notes")).toBeTruthy();
  });

  it("keeps a header without name or description as text", async () => {
    const { resources } = skillPage();
    await settle();
    const text = "---\nowner: docs\n---\nKeep it short.";
    fireEvent.changeText(screen.getByLabelText("Instructions"), text);
    expect(first(draftForm(resources).skills).body).toBe(text);
  });

  it("fills an empty name and description from a pasted SKILL.md", async () => {
    const { resources } = skillPage();
    await settle();
    fireEvent.changeText(
      screen.getByLabelText("Instructions"),
      "---\nname: release-notes\ndescription: Writes release notes.\n---\nKeep it short.",
    );
    expect(first(draftForm(resources).skills)).toMatchObject({
      name: "Release notes",
      description: "Writes release notes.",
    });
  });

  it("shows the skill's problems below its instructions", async () => {
    skillPage({ ...emptySkillForm(), name: "Notes" });
    await settle();
    expect(screen.getByText("Write its instructions.")).toBeTruthy();
    expect(screen.queryByText("Enter a name.")).toBeNull();
  });

  it("removes the skill and goes back", async () => {
    const { resources, navigation } = skillPage();
    await settle();
    fireEvent.press(screen.getByRole("button", { name: "Remove skill" }));
    expect(navigation.pop).toHaveBeenCalled();
    expect(draftForm(resources).skills).toEqual([]);
  });

  it("says a removed skill is gone", async () => {
    const resources = draftStore({ ...emptyPluginForm(), skills: [] }, null);
    renderSettingsPage(<PluginSkillPage draftKey="d1" uid="gone" />, {
      client: editorClient(),
      environment: { resources },
    });
    await settle();
    expect(screen.getByText("Removed")).toBeTruthy();
  });
});
