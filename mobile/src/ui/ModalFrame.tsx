import React from "react";
import { View } from "react-native";
import {
  Host,
  NavigationStack,
  RNHostView,
  Text,
  Toolbar,
  ToolbarItem,
  VStack,
} from "@expo/ui/swift-ui";
import {
  font,
  foregroundStyle,
  lineLimit,
  navigationBarTitleDisplayMode,
  navigationTitle,
} from "@expo/ui/swift-ui/modifiers";
import type { ModalFrameProps } from "./ModalFrame.types";
import { ModalToolbarItems, useSearchModifiers } from "./ModalToolbar.ios";
import { NativeFormContent } from "./nativeForm/FormContent.ios";
import { useTheme } from "./theme";

/**
 * A SwiftUI navigation bar above a native form or React Native content: the
 * system owns the title (large for collections, inline otherwise), search
 * and glass items.
 */
export function ModalFrame({
  title,
  subtitle,
  onClose,
  largeTitle,
  actions,
  onAction,
  primaryAction,
  search,
  form,
  children,
}: ModalFrameProps): React.JSX.Element {
  const { theme } = useTheme();
  const searchModifiers = useSearchModifiers(search);
  return (
    <Host
      // The canvas behind the SwiftUI views, as in the settings stack.
      style={{ flex: 1, backgroundColor: theme.background }}
      colorScheme={theme.scheme}
      seedColor={theme.primary}
    >
      <NavigationStack>
        <Toolbar
          modifiers={[
            navigationTitle(subtitle ? "" : title),
            // A two-line title sits inline in the bar's center.
            navigationBarTitleDisplayMode(
              largeTitle && !subtitle ? "large" : "inline",
            ),
            ...searchModifiers,
          ]}
        >
          {form ? (
            // Inside the stack, as on a settings page: the large title
            // collapses and the bar's scroll edge follows the list.
            <NativeFormContent
              sections={form.sections}
              onRefresh={form.onRefresh}
              empty={form.empty}
              loading={form.loading}
              testID={form.testID}
            />
          ) : (
            <RNHostView>
              <View style={{ flex: 1 }}>{children}</View>
            </RNHostView>
          )}
          <Toolbar.Content>
            {subtitle ? (
              <ToolbarItem placement="principal">
                <VStack spacing={1}>
                  <Text
                    modifiers={[
                      font({ weight: "semibold" }),
                      foregroundStyle(theme.text),
                      lineLimit(1),
                    ]}
                  >
                    {title}
                  </Text>
                  <Text
                    modifiers={[
                      font({ size: 12 }),
                      foregroundStyle(theme.mutedText),
                      lineLimit(1),
                    ]}
                  >
                    {subtitle}
                  </Text>
                </VStack>
              </ToolbarItem>
            ) : null}
            <ModalToolbarItems
              onClose={onClose}
              primaryAction={primaryAction}
              actions={actions}
              onAction={onAction}
            />
          </Toolbar.Content>
        </Toolbar>
      </NavigationStack>
    </Host>
  );
}
