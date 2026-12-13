import React from "react";
import { Host } from "@expo/ui/swift-ui";
import type { NativeFormProps } from "./NativeForm.types";
import { NativeFormContent } from "./nativeForm/FormContent.ios";
import { useTheme } from "./theme";
import { definedProps } from "./definedProps";

/** SwiftUI Form: grouped sections, native controls, swipe actions and context menus. */
export function NativeForm({
  sections,
  onRefresh,
  empty,
  loading,
  testID,
}: NativeFormProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Host
      style={{ flex: 1 }}
      colorScheme={theme.scheme}
      seedColor={theme.primary}
      {...definedProps({ testID })}
    >
      <NativeFormContent
        sections={sections}
        onRefresh={onRefresh}
        empty={empty}
        loading={loading}
      />
    </Host>
  );
}
