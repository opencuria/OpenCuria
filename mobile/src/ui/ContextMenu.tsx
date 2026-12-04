import React from "react";
import { View } from "react-native";
import {
  ContextMenu,
  Group,
  Host,
  RNHostView,
  Section,
} from "@expo/ui/swift-ui";
import { contentShape, shapes } from "@expo/ui/swift-ui/modifiers";
import type { NativeContextMenuProps } from "./ContextMenu.types";
import { useTheme } from "./theme";
import { MenuActionButton } from "./MenuActionButton.ios";

/** UIContextMenu that lifts the content on long press; taps reach the content. */
export function NativeContextMenu({
  label,
  actions,
  onSelect,
  fitContent,
  previewRadius,
  children,
}: NativeContextMenuProps): React.JSX.Element {
  const { theme } = useTheme();
  const content = (
    // RNHostView preserves the row's touch target and intrinsic height.
    <RNHostView matchContents={fitContent ? true : { vertical: true }}>
      {/*
        RNHostView lays out its first child as a separate Yoga root that
        SwiftUI also frames, so a margin on it would race between both
        and shift the row. A plain, unflattened root keeps the content's
        own margins inside Yoga.
      */}
      <View collapsable={false}>{children()}</View>
    </RNHostView>
  );
  return (
    <Host
      matchContents={fitContent ? true : { vertical: true }}
      style={fitContent ? undefined : { width: "100%" }}
      colorScheme={theme.scheme}
      seedColor={theme.primary}
      ignoreSafeArea="all"
    >
      <ContextMenu>
        <ContextMenu.Trigger>
          {previewRadius === undefined ? (
            content
          ) : (
            <Group
              modifiers={[
                contentShape(
                  shapes.roundedRectangle({ cornerRadius: previewRadius }),
                  "contextMenuPreview",
                ),
              ]}
            >
              {content}
            </Group>
          )}
        </ContextMenu.Trigger>
        <ContextMenu.Items>
          <Section title={label}>
            {actions.map((action) => (
              <MenuActionButton
                key={action.id}
                action={action}
                onSelect={onSelect}
              />
            ))}
          </Section>
        </ContextMenu.Items>
      </ContextMenu>
    </Host>
  );
}
