/** The skills a user message was sent with, below its bubble as in the webapp. */
import React from "react";
import { Text, View } from "react-native";
import { Sparkles } from "lucide-react-native";
import type { MessageSkill } from "@opencuria/chat-core/messageSkills";
import { useTheme } from "../../ui/theme";
import { styles } from "./transcriptShared";

export function PromptSkills({
  skills,
  testID,
}: {
  skills: MessageSkill[];
  testID: string;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (!skills.length) return null;
  return (
    <View style={styles.promptSkills} testID={testID}>
      {skills.map((skill) => (
        <View
          key={skill.id}
          accessible
          accessibilityLabel={`Skill ${skill.name}`}
          style={[styles.promptSkill, { backgroundColor: theme.surfaceMuted }]}
        >
          <Sparkles size={11} color={theme.primary} />
          <Text
            numberOfLines={1}
            style={[styles.promptSkillName, { color: theme.text }]}
          >
            {skill.name}
          </Text>
        </View>
      ))}
    </View>
  );
}
