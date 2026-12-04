import React from "react";
import { Image } from "expo-image";
import { FileText, Sparkles, X } from "lucide-react-native";
import { ScrollView, StyleSheet, Text, View } from "react-native";
import { NativeAction } from "../../ui/controls";
import { useTheme } from "../../ui/theme";
import type { ComposerAttachment } from "../../platform/pickers";
import type { ComposerSkill } from "./ChatComposer.types";

/** Skills chosen for the next turn, each removable. */
export function SkillChips({
  skills,
  onRemove,
}: {
  skills: ComposerSkill[];
  onRemove: (id: string) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ScrollView
      horizontal
      scrollsToTop={false}
      showsHorizontalScrollIndicator={false}
      contentContainerStyle={styles.chips}
    >
      {skills.map((skill) => (
        <View
          key={skill.id}
          style={[styles.skillChip, { backgroundColor: theme.surfaceMuted }]}
        >
          <Sparkles size={13} color={theme.primary} />
          <Text
            numberOfLines={1}
            style={[styles.skillName, { color: theme.text }]}
          >
            {skill.name}
          </Text>
          <NativeAction
            accessibilityRole="button"
            accessibilityLabel={`Remove ${skill.name} skill`}
            hitSlop={6}
            onPress={() => {
              onRemove(skill.id);
            }}
            style={styles.chipRemove}
          >
            <X size={14} color={theme.mutedText} />
          </NativeAction>
        </View>
      ))}
    </ScrollView>
  );
}

/** Attachments of the draft: picture thumbnails or file icons, removable. */
export function AttachmentChips({
  attachments,
  onRemove,
}: {
  attachments: ComposerAttachment[];
  onRemove: (id: string) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ScrollView
      horizontal
      scrollsToTop={false}
      showsHorizontalScrollIndicator={false}
      contentContainerStyle={styles.chips}
    >
      {attachments.map((attachment) => (
        <View
          key={attachment.id}
          style={[
            styles.attachmentChip,
            { backgroundColor: theme.surfaceMuted },
          ]}
        >
          {isImage(attachment) ? (
            <Image
              source={{ uri: attachment.uri }}
              contentFit="cover"
              style={[
                styles.attachmentThumbnail,
                { backgroundColor: theme.controlFill },
              ]}
              accessibilityLabel={`${attachment.name} preview`}
            />
          ) : (
            <FileText size={14} color={theme.mutedText} />
          )}
          <Text
            numberOfLines={1}
            style={[styles.skillName, { color: theme.text }]}
          >
            {attachment.name}
          </Text>
          <NativeAction
            accessibilityRole="button"
            accessibilityLabel={`Remove ${attachment.name}`}
            onPress={() => {
              onRemove(attachment.id);
            }}
            style={styles.chipRemove}
          >
            <X size={14} color={theme.mutedText} />
          </NativeAction>
        </View>
      ))}
    </ScrollView>
  );
}

function isImage(attachment: ComposerAttachment): boolean {
  return (
    attachment.kind === "image" ||
    attachment.mimeType?.toLowerCase().startsWith("image/") === true
  );
}

const styles = StyleSheet.create({
  settings: { flex: 1, flexDirection: "row", minWidth: 0 },
  chips: {
    alignItems: "center",
    gap: 7,
    paddingVertical: 8,
    paddingHorizontal: 12,
  },
  skillChip: {
    minHeight: 34,
    maxWidth: 240,
    borderRadius: 18,
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    paddingLeft: 10,
    paddingRight: 4,
  },
  attachmentChip: {
    minHeight: 38,
    maxWidth: 260,
    borderRadius: 19,
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    paddingLeft: 5,
    paddingRight: 4,
  },
  attachmentThumbnail: {
    width: 30,
    height: 30,
    borderRadius: 10,
  },
  skillName: { maxWidth: 170, fontSize: 13, fontWeight: "500" },
  chipRemove: {
    width: 30,
    height: 30,
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 15,
  },
});
