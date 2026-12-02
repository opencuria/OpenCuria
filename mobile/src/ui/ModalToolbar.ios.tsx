import React, { useEffect, useRef } from "react";
import { isLiquidGlassAvailable } from "expo-glass-effect";
import {
  Button,
  Menu,
  ProgressView,
  ToolbarItem,
  useNativeState,
} from "@expo/ui/swift-ui";
import {
  accessibilityLabel,
  buttonStyle,
  disabled,
  labelStyle,
  searchable,
  tint,
  type ModifierConfig,
} from "@expo/ui/swift-ui/modifiers";
import type { NativeSymbol } from "./controls.types";
import type { ModalPrimaryAction, ModalSearch } from "./ModalFrame.types";
import type { NativeMenuAction } from "./NativeMenu";
import { ProminentLabel } from "./ProminentLabel.ios";
import { useTheme } from "./theme";

/** A confirmation is a prominent liquid-glass capsule on iOS 26, filled before it. */
const CONFIRM_STYLE = isLiquidGlassAvailable()
  ? "glassProminent"
  : "borderedProminent";

/**
 * Navigation-bar search whose text SwiftUI owns; JavaScript only learns
 * about edits. Returns the `searchable` modifier, or none without search.
 */
export function useSearchModifiers(
  search: ModalSearch | undefined,
): ModifierConfig[] {
  const text = useNativeState(search?.value ?? "");
  const latest = useRef(search?.value ?? "");
  useEffect(() => {
    if (search && search.value !== latest.current) {
      latest.current = search.value;
      text.set(search.value);
    }
  }, [search, text]);
  if (!search) return [];
  return [
    searchable(text, {
      prompt: search.placeholder,
      onChange: (value) => {
        latest.current = value;
        search.onChange(value);
      },
    }),
  ];
}

/**
 * The toolbar every sheet and settings page shares: close (×) leading, the
 * main action and the overflow menu ("…") trailing.
 */
export function ModalToolbarItems({
  onClose,
  primaryAction,
  actions,
  onAction,
}: {
  onClose?: () => void;
  primaryAction?: ModalPrimaryAction;
  actions?: NativeMenuAction[];
  onAction?: (id: string) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const inactive = Boolean(primaryAction?.disabled);
  return (
    <>
      {onClose ? (
        <ToolbarItem placement="topBarLeading">
          {/* Below iOS 26 the close role is dropped and a bare close button
              draws nothing, so it carries its own xmark. */}
          <Button
            role="close"
            label="Close"
            systemImage="xmark"
            onPress={onClose}
            modifiers={[labelStyle("iconOnly"), accessibilityLabel("Close")]}
          />
        </ToolbarItem>
      ) : null}
      {primaryAction ? (
        <ToolbarItem
          placement={
            primaryAction.symbol ? "primaryAction" : "confirmationAction"
          }
        >
          {primaryAction.busy ? (
            <ProgressView />
          ) : primaryAction.symbol ? (
            <Button
              label={primaryAction.title}
              systemImage={primaryAction.symbol}
              testID={primaryAction.testID}
              onPress={primaryAction.onPress}
              modifiers={[
                labelStyle("iconOnly"),
                tint(theme.primary),
                disabled(inactive),
                accessibilityLabel(primaryAction.title),
              ]}
            />
          ) : (
            // SwiftUI draws white on the tint, which vanishes on the
            // near-white ink of dark mode; the label sets its own color.
            <Button
              testID={primaryAction.testID}
              onPress={primaryAction.onPress}
              modifiers={[
                buttonStyle(CONFIRM_STYLE),
                tint(theme.primary),
                disabled(inactive),
                accessibilityLabel(primaryAction.title),
              ]}
            >
              <ProminentLabel title={primaryAction.title} enabled={!inactive} />
            </Button>
          )}
        </ToolbarItem>
      ) : null}
      {actions?.length ? (
        <ToolbarItem placement="topBarTrailing">
          <Menu
            label="More"
            systemImage="ellipsis"
            modifiers={[labelStyle("iconOnly")]}
          >
            {actions.map((action) => (
              <Button
                key={action.id}
                label={action.title}
                systemImage={
                  action.selected
                    ? "checkmark"
                    : (action.symbol as NativeSymbol | undefined)
                }
                role={action.destructive ? "destructive" : undefined}
                modifiers={[disabled(Boolean(action.disabled))]}
                onPress={() => onAction?.(action.id)}
              />
            ))}
          </Menu>
        </ToolbarItem>
      ) : null}
    </>
  );
}
