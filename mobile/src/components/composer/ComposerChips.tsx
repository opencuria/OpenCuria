import React from "react";
import { Image } from "expo-image";
import { FileText, Sparkles, X } from "lucide-react-native";
import {
  ScrollView,
  StyleSheet,
  Text,
  View,
  type StyleProp,
  type ViewStyle,
} from "react-native";
import { NativeAction } from "../../ui/controls";
import { definedProps } from "../../ui/definedProps";
import { useTheme } from "../../ui/theme";
import type { ComposerAttachment } from "../../platform/pickers";
import type { ComposerSkill } from "./ChatComposer.types";

/** A horizontal strip of chips above the composer's field. */
function ChipStrip({
  children,
}: {
  children: React.ReactNode;
}): React.JSX.Element {
  return (
    <ScrollView
      horizontal
      scrollsToTop={false}
      showsHorizontalScrollIndicator={false}
      contentContainerStyle={styles.chips}
    >
      {children}
    </ScrollView>
  );
}

interface RemovableChipProps {
  /** The skill icon or the attachment's thumbnail. */
  leading: React.ReactNode;
  name: string;
  removeLabel: string;
  onRemove: () => void;
  style: StyleProp<ViewStyle>;
  hitSlop?: number;
}

/** A chip with its name and a button that removes it. */
function RemovableChip({
  leading,
  name,
  removeLabel,
  onRemove,
  style,
  hitSlop,
}: RemovableChipProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={[style, { backgroundColor: theme.surfaceMuted }]}>
      {leading}
      <Text numberOfLines={1} style={[styles.skillName, { color: theme.text }]}>
        {name}
      </Text>
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={removeLabel}
        {...definedProps({ hitSlop })}
        onPress={onRemove}
        style={styles.chipRemove}
      >
        <X size={14} color={theme.mutedText} />
      </NativeAction>
    </View>
  );
}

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
    <ChipStrip>
      {skills.map((skill) => (
        <RemovableChip
          key={skill.id}
          leading={<Sparkles size={13} color={theme.primary} />}
          name={skill.name}
          removeLabel={`Remove ${skill.name} skill`}
          hitSlop={6}
          onRemove={() => {
            onRemove(skill.id);
          }}
          style={styles.skillChip}
        />
      ))}
    </ChipStrip>
  );
}

/** A picture's thumbnail, or a file icon. */
function AttachmentPreview({
  attachment,
}: {
  attachment: ComposerAttachment;
}): React.JSX.Element {
  const { theme } = useTheme();
  if (!isImage(attachment))
    return <FileText size={14} color={theme.mutedText} />;
  return (
    <Image
      source={{ uri: attachment.uri }}
      contentFit="cover"
      style={[
        styles.attachmentThumbnail,
        { backgroundColor: theme.controlFill },
      ]}
      accessibilityLabel={`${attachment.name} preview`}
    />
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
  return (
    <ChipStrip>
      {attachments.map((attachment) => (
        <RemovableChip
          key={attachment.id}
          leading={<AttachmentPreview attachment={attachment} />}
          name={attachment.name}
          removeLabel={`Remove ${attachment.name}`}
          onRemove={() => {
            onRemove(attachment.id);
          }}
          style={styles.attachmentChip}
        />
      ))}
    </ChipStrip>
  );
}

function isImage(attachment: ComposerAttachment): boolean {
  return (
    attachment.kind === "image" ||
    attachment.mimeType?.toLowerCase().startsWith("image/") === true
  );
}

const styles = StyleSheet.create({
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
