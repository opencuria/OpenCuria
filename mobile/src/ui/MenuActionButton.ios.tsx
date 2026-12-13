import React from "react";
import { Button } from "@expo/ui/swift-ui";
import { disabled } from "@expo/ui/swift-ui/modifiers";
import type { NativeSymbol } from "./controls.types";
import { definedProps } from "./definedProps";
import type { NativeMenuAction } from "./NativeMenu";

/**
 * One entry of a SwiftUI menu or context menu. With `marksSelection`, a
 * selected action shows a checkmark instead of its symbol.
 */
export function MenuActionButton({
  action,
  onSelect,
  marksSelection = false,
}: {
  action: NativeMenuAction;
  onSelect: (id: string) => void;
  marksSelection?: boolean;
}): React.JSX.Element {
  const symbol =
    marksSelection && action.selected ? "checkmark" : action.symbol;
  return (
    <Button
      label={action.title}
      {...definedProps({
        systemImage: symbol as NativeSymbol | undefined,
        role: action.destructive ? ("destructive" as const) : undefined,
      })}
      modifiers={[disabled(Boolean(action.disabled))]}
      onPress={() => {
        onSelect(action.id);
      }}
    />
  );
}
