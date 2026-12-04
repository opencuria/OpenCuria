import React from "react";
import { DropdownMenuItem, Text } from "@expo/ui/jetpack-compose";
import type { NativeMenuAction } from "./NativeMenu";
import { useTheme } from "./theme";

/** One entry of a Material dropdown menu; destructive entries are red. */
export function ActionMenuItem({
  action,
  onSelect,
}: {
  action: NativeMenuAction;
  onSelect: (id: string) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <DropdownMenuItem
      enabled={!action.disabled}
      elementColors={{
        textColor: action.destructive ? theme.danger : theme.text,
        disabledTextColor: theme.subtleText,
      }}
      onClick={() => {
        onSelect(action.id);
      }}
    >
      <DropdownMenuItem.Text>
        <Text>{action.title}</Text>
      </DropdownMenuItem.Text>
    </DropdownMenuItem>
  );
}
