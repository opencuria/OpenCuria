import React from "react";
import { StyleSheet, View } from "react-native";
import { isLiquidGlassAvailable } from "expo-glass-effect";
import {
  Button as SwiftButton,
  Host,
  Image,
  RNHostView,
} from "@expo/ui/swift-ui";
import {
  accessibilityLabel,
  accessibilityHint,
  accessibilityValue,
  buttonStyle,
  buttonBorderShape,
  controlSize,
  disabled,
  font,
  foregroundStyle,
  frame,
  labelStyle,
  onLongPressGesture,
  tint,
  type ModifierConfig,
} from "@expo/ui/swift-ui/modifiers";
import type {
  ButtonProps,
  IconButtonProps,
  NativeActionProps,
  NativeSymbol,
} from "./controls.types";
import {
  controlContentStyle,
  controlLayout,
  hugsContent,
} from "./controlLayout";
import { useInk } from "./ink";
import { statusColor } from "./statusColors";
import { ProminentLabel } from "./ProminentLabel.ios";
import { useTheme, type OpenCuriaTheme } from "./theme";
import { definedProps } from "./definedProps";

/** Floating controls are liquid glass on iOS 26 and bordered before it. */
const FLOATING_STYLE = isLiquidGlassAvailable() ? "glass" : "bordered";

type SwiftButtonStyle = Parameters<typeof buttonStyle>[0];
type ButtonVariant = NonNullable<ButtonProps["variant"]>;
type IconTone = NonNullable<IconButtonProps["tone"]>;

const BUTTON_STYLES: Record<ButtonVariant, SwiftButtonStyle> = {
  primary: "borderedProminent",
  danger: "borderedProminent",
  ghost: "borderless",
  secondary: "bordered",
  outline: "bordered",
};

const ICON_BUTTON_STYLES: Record<IconTone, SwiftButtonStyle> = {
  primary: "borderedProminent",
  floating: FLOATING_STYLE,
  neutral: "borderless",
  danger: "borderless",
  quiet: "borderless",
};

function iconTint(tone: IconTone, theme: OpenCuriaTheme): string {
  if (tone === "danger") return theme.danger;
  if (tone === "floating") return theme.text;
  if (tone === "quiet") return theme.mutedText;
  return theme.primary;
}

function buttonModifiers({
  variant,
  compact,
  shape,
  hug,
  inactive,
  label,
  theme,
}: {
  variant: ButtonVariant;
  compact: boolean;
  shape: ButtonProps["shape"];
  hug: boolean;
  inactive: boolean;
  label: string;
  theme: OpenCuriaTheme;
}): ModifierConfig[] {
  return [
    buttonStyle(BUTTON_STYLES[variant]),
    controlSize(compact ? "regular" : "large"),
    ...(shape ? [buttonBorderShape(shape)] : []),
    frame(hug ? { minHeight: 44 } : { maxWidth: Infinity, minHeight: 44 }),
    // Danger fills with the system red (white label in both modes);
    // the others take the ink (a primary label sets its own color).
    tint(variant === "danger" ? statusColor("critical", theme) : theme.primary),
    disabled(inactive),
    accessibilityLabel(label),
  ];
}

/** SwiftUI owns highlighting, hit testing, disabled state and button appearance. */
export function Button({
  title,
  symbol,
  variant = "secondary",
  busy,
  compact,
  shape,
  disabled: inactive,
  onPress,
  style,
  accessibilityLabel: accessibleLabel,
  testID,
}: ButtonProps): React.JSX.Element {
  const { theme } = useTheme();
  const layout = controlLayout(style);
  const hug = hugsContent(layout);
  const label = busy ? `${title}…` : title;
  const blocked = inactive === true || busy === true;
  const shared = {
    onPress: () => onPress?.(),
    modifiers: buttonModifiers({
      variant,
      compact: Boolean(compact),
      shape,
      hug,
      inactive: blocked,
      label: accessibleLabel ?? title,
      theme,
    }),
    ...definedProps({
      testID,
      role: variant === "danger" ? ("destructive" as const) : undefined,
    }),
  };
  return (
    <Host
      matchContents={{ vertical: true, horizontal: hug }}
      colorScheme={theme.scheme}
      seedColor={theme.primary}
      ignoreSafeArea="all"
      style={[{ alignSelf: "stretch" }, layout]}
    >
      {variant === "primary" ? (
        <SwiftButton {...shared}>
          <ProminentLabel title={label} symbol={symbol} enabled={!blocked} />
        </SwiftButton>
      ) : (
        <SwiftButton
          {...shared}
          label={label}
          {...definedProps({ systemImage: symbol })}
        />
      )}
    </Host>
  );
}

function iconButtonModifiers({
  tone,
  inactive,
  label,
  hint,
  value,
  theme,
}: {
  tone: IconTone;
  inactive: boolean;
  label: string;
  hint: string | undefined;
  value: string | undefined;
  theme: OpenCuriaTheme;
}): ModifierConfig[] {
  return [
    buttonStyle(ICON_BUTTON_STYLES[tone]),
    buttonBorderShape("circle"),
    labelStyle("iconOnly"),
    controlSize("large"),
    // Quiet symbols follow the subheadline size instead of the large control.
    ...(tone === "quiet" ? [font({ textStyle: "subheadline" })] : []),
    frame({ minWidth: 44, minHeight: 44 }),
    disabled(inactive),
    tint(iconTint(tone, theme)),
    accessibilityLabel(label),
    ...(hint ? [accessibilityHint(hint)] : []),
    ...(value ? [accessibilityValue(value)] : []),
  ];
}

/** The symbol drawn by the button itself, or the custom icon it hosts. */
function IconButtonContent({
  filled,
  icon,
  inactive,
}: {
  filled: NativeSymbol | undefined;
  icon: React.ReactNode;
  inactive: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  if (filled)
    return (
      <Image
        systemName={filled}
        modifiers={[
          font({ textStyle: "body", weight: "semibold" }),
          ...(inactive ? [] : [foregroundStyle(theme.primaryForeground)]),
        ]}
      />
    );
  return (
    <RNHostView matchContents>
      <View style={styles.icon}>{icon}</View>
    </RNHostView>
  );
}

/** System symbols and native button styles, including the filled send/stop action. */
export function IconButton({
  icon,
  symbol,
  label,
  size = 44,
  tone = "neutral",
  disabled: inactive,
  onPress,
  accessibilityHint: hint,
  accessibilityValue: value,
  testID,
}: IconButtonProps): React.JSX.Element {
  const { theme } = useTheme();
  // A filled ink circle draws its symbol itself, in the label-on-ink color.
  const filled = tone === "primary" ? symbol : undefined;
  const shared = {
    ...definedProps({
      label: symbol && !filled ? label : undefined,
      systemImage: filled ? undefined : symbol,
      testID,
    }),
    onPress: () => onPress?.(),
    modifiers: iconButtonModifiers({
      tone,
      inactive: Boolean(inactive),
      label,
      hint,
      value: value?.text,
      theme,
    }),
  };
  return (
    <Host
      colorScheme={theme.scheme}
      seedColor={theme.primary}
      ignoreSafeArea="all"
      style={{ width: Math.max(44, size), height: Math.max(44, size) }}
    >
      {filled || !symbol ? (
        <SwiftButton {...shared}>
          <IconButtonContent
            filled={filled}
            icon={icon}
            inactive={Boolean(inactive)}
          />
        </SwiftButton>
      ) : (
        <SwiftButton {...shared} />
      )}
    </Host>
  );
}

/** A native button for transcript content such as files and disclosure rows. */
export function NativeAction({
  children,
  onPress,
  onLongPress,
  disabled: inactive,
  fitContent,
  style,
  testID,
  accessibilityLabel: label,
  accessibilityHint: hint,
}: NativeActionProps): React.JSX.Element {
  // On glass the host follows its look, so the content's ink can too.
  const ink = useInk();
  return (
    <View style={controlLayout(style)}>
      <Host
        style={fitContent ? undefined : { width: "100%" }}
        matchContents={fitContent ? true : { vertical: true }}
        {...definedProps({ colorScheme: ink.scheme })}
        seedColor={ink.primary}
        ignoreSafeArea="all"
      >
        <SwiftButton
          onPress={() => onPress?.()}
          {...definedProps({ testID })}
          modifiers={[
            buttonStyle("borderless"),
            disabled(Boolean(inactive)),
            ...(onLongPress ? [onLongPressGesture(onLongPress)] : []),
            ...(label ? [accessibilityLabel(label)] : []),
            ...(hint ? [accessibilityHint(hint)] : []),
          ]}
        >
          <RNHostView matchContents={fitContent ? true : { vertical: true }}>
            <View style={controlContentStyle(style)}>{children}</View>
          </RNHostView>
        </SwiftButton>
      </Host>
    </View>
  );
}

const styles = StyleSheet.create({
  icon: {
    width: 24,
    height: 24,
    alignItems: "center",
    justifyContent: "center",
  },
});
