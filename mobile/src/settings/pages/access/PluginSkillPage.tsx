/** A skill of the plugin being edited: name, description and instructions. */
import React from "react";
import {
  removeEntry,
  updateEntry,
  type PluginSkillForm,
} from "@opencuria/chat-core/pluginForms";
import {
  applySkillMarkdown,
  parseSkillMarkdown,
} from "@opencuria/chat-core/pluginFormImports";
import {
  entryErrors,
  skillLabel,
} from "@opencuria/chat-core/pluginFormValidation";
import { useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePluginDraft } from "./usePluginDraft";
import { REMOVED, removeSection, useDraftErrors } from "./pluginEntryParts";

/**
 * One skill of a plugin draft. Pasting a SKILL.md fills in an empty name
 * and description from its frontmatter.
 */
export function PluginSkillPage({
  draftKey,
  uid,
}: {
  draftKey: string;
  uid: string;
}): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const { draft, update } = usePluginDraft(draftKey);
  const errors = useDraftErrors(draft?.form);
  const index =
    draft?.form.skills.findIndex((entry) => entry.uid === uid) ?? -1;
  const skill = index >= 0 ? draft!.form.skills[index] : undefined;
  if (!skill)
    return <SettingsPage title="Skill" sections={[]} empty={REMOVED} />;

  const edit = (change: (entry: PluginSkillForm) => PluginSkillForm) => {
    update((form) => updateEntry(form, "skills", uid, change));
  };
  const problems = entryErrors(errors, skillLabel(index));
  return (
    <SettingsPage
      title={skill.name.trim() || "Skill"}
      sections={[
        {
          id: "skill",
          footer:
            "Agents see the description and load the instructions when a task matches it.",
          rows: [
            {
              kind: "text",
              id: "skill-name",
              label: "Name",
              value: skill.name,
              autoFocus: !skill.id && !skill.name,
              onChange: (name) => {
                edit((entry) => ({ ...entry, name }));
              },
            },
            {
              kind: "text",
              id: "skill-description",
              label: "Description",
              value: skill.description,
              multiline: true,
              prose: true,
              lines: [2, 4],
              onChange: (description) => {
                edit((entry) => ({ ...entry, description }));
              },
            },
          ],
        },
        {
          id: "instructions",
          footer: problems.join(" ") || undefined,
          footerTone: "danger",
          rows: [
            {
              kind: "text",
              id: "skill-body",
              label: "Instructions",
              value: skill.body,
              multiline: true,
              prose: true,
              lines: [8, 20],
              onChange: (body) => {
                edit((entry) => {
                  // Only a real SKILL.md header; a leading "---" rule stays text.
                  const document = parseSkillMarkdown(body);
                  return document.name || document.description
                    ? applySkillMarkdown(entry, body)
                    : { ...entry, body };
                });
              },
            },
          ],
        },
        removeSection("Remove skill", () => {
          navigation.pop();
          update((form) => removeEntry(form, "skills", uid));
        }),
      ]}
      testID="settings-plugin-skill"
    />
  );
}
