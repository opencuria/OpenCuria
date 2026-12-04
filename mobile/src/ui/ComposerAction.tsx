import React from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import type { LucideIcon } from "lucide-react-native";
import { NativeAction } from "./controls";
import { useInk, type Ink } from "./ink";

interface ComposerActionContentProps {
  icon: LucideIcon;
  title?: string;
  primary?: boolean;
  disabled?: boolean;
  busy?: boolean;
  iconSize?: number;
  strokeWidth?: number;
  filledIcon?: boolean;
}

/** Ink fills the primary action; the others stay neutral and fade out. */
function actionColors(ink: Ink, primary: boolean, disabled: boolean) {
  if (!primary)
    return {
      foreground: ink.mutedText,
      fill: ink.controlFill,
      opacity: disabled ? 0.38 : 1,
    };
  return {
    foreground: disabled ? ink.subtleText : ink.background,
    fill: disabled ? ink.controlFill : ink.text,
    opacity: 1,
  };
}

/** The composer's 36-point circle (or labelled capsule) in a 44-point target. */
export function ComposerActionContent(
  props: ComposerActionContentProps,
): React.JSX.Element {
  const { icon: Icon, title } = props;
  const primary = props.primary === true;
  const ink = useInk();
  const { foreground, fill, opacity } = actionColors(
    ink,
    primary,
    props.disabled === true,
  );
  return (
    <View style={styles.target}>
      <View
        style={[
          styles.control,
          title ? styles.labelled : styles.circle,
          { backgroundColor: fill, opacity },
        ]}
      >
        {props.busy ? (
          <ActivityIndicator size="small" color={foreground} />
        ) : (
          <Icon
            size={props.iconSize ?? (primary ? 22 : 21)}
            strokeWidth={props.strokeWidth ?? (primary ? 2.25 : 2)}
            color={foreground}
            fill={props.filledIcon ? foreground : "none"}
          />
        )}
        {title ? (
          <Text numberOfLines={1} style={[styles.title, { color: foreground }]}>
            {title}
          </Text>
        ) : null}
      </View>
    </View>
  );
}

/** Shared native action for the chat and Git composers. */
export function ComposerAction({
  label,
  onPress,
  onLongPress,
  accessibilityHint,
  testID,
  ...content
}: ComposerActionContentProps & {
  label: string;
  onPress: () => void;
  onLongPress?: (() => void) | undefined;
  accessibilityHint?: string | undefined;
  testID?: string;
}): React.JSX.Element {
  const inactive = content.disabled === true || content.busy === true;
  return (
    <NativeAction
      fitContent
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityHint={accessibilityHint}
      accessibilityState={{ busy: Boolean(content.busy) }}
      // An unavailable primary action must still allow opening its menu.
      disabled={inactive && !onLongPress}
      onPress={() => {
        if (!inactive) onPress();
      }}
      onLongPress={onLongPress}
      style={styles.action}
      testID={testID}
    >
      <ComposerActionContent {...content} disabled={inactive} />
    </NativeAction>
  );
}

const styles = StyleSheet.create({
  action: { minWidth: 44, height: 44 },
  target: {
    minWidth: 44,
    height: 44,
    padding: 4,
    alignItems: "center",
    justifyContent: "center",
  },
  control: {
    height: 36,
    borderRadius: 18,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 6,
  },
  circle: { width: 36 },
  labelled: { paddingHorizontal: 12 },
  title: { fontSize: 15, fontWeight: "600" },
});
