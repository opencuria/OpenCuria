import React from "react";
import type { Plugin } from "@opencuria/chat-core/plugins";
import { TextPage } from "../TextPage";
import { usePlugins } from "./resources";

function findSkill(
  plugins: Plugin[] | undefined,
  pluginId: string,
  skillId: string,
) {
  return plugins
    ?.find((entry) => entry.id === pluginId)
    ?.skills.find((entry) => entry.id === skillId);
}

/** A skill of a plugin, read-only: its description and instructions. */
export function PluginSkillViewPage({
  pluginId,
  skillId,
}: {
  pluginId: string;
  skillId: string;
}): React.JSX.Element {
  const plugins = usePlugins();
  const skill = findSkill(plugins.data, pluginId, skillId);
  return (
    <TextPage
      title={skill?.name ?? "Skill"}
      label="Instructions"
      text={plugins.data ? (skill?.body ?? "") : undefined}
      notice={skill?.description}
      noticeTone="default"
      monospace={false}
      loading={!plugins.data && !plugins.error}
      error={plugins.error}
      onRetry={() => void plugins.reload()}
      things="skill"
      emptyText="This skill no longer exists."
      testID="settings-plugin-skill-view"
    />
  );
}
