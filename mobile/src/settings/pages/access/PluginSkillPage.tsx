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
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePluginDraft } from "./usePluginDraft";
import {
  REMOVED,
  findEntry,
  removeSection,
  useDraftErrors,
} from "./pluginEntryParts";

type SkillEdit = (change: (entry: PluginSkillForm) => PluginSkillForm) => void;

function skillSection(
  skill: PluginSkillForm,
  edit: SkillEdit,
): NativeFormSection {
  return {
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
  };
}

function instructionsSection(
  skill: PluginSkillForm,
  problems: string[],
  edit: SkillEdit,
): NativeFormSection {
  return {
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
  };
}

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
  const found = findEntry(draft?.form.skills, uid);
  if (!found)
    return <SettingsPage title="Skill" sections={[]} empty={REMOVED} />;
  const { entry: skill, index } = found;

  const edit: SkillEdit = (change) => {
    update((form) => updateEntry(form, "skills", uid, change));
  };
  return (
    <SettingsPage
      title={skill.name.trim() || "Skill"}
      sections={[
        skillSection(skill, edit),
        instructionsSection(
          skill,
          entryErrors(errors, skillLabel(index)),
          edit,
        ),
        removeSection("Remove skill", () => {
          navigation.pop();
          update((form) => removeEntry(form, "skills", uid));
        }),
      ]}
      testID="settings-plugin-skill"
    />
  );
}
