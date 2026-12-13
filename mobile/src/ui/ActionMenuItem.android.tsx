import React from "react";
import { DropdownMenuItem, Text } from "@expo/ui/jetpack-compose";
import { definedProps } from "./definedProps";
import type { NativeMenuAction } from "./NativeMenu";
import { menuItemColors } from "./nativeForm/parts.android";
import { useTheme } from "./theme";

export interface ActionMenuItemProps {
  action: NativeMenuAction;
  onSelect: (id: string) => void;
  /** The title in a style of its own; plain text otherwise. */
  label?: React.ReactNode;
  /** E.g. the checkmark of the chosen entry. */
  trailingIcon?: React.ReactNode;
}

/** One entry of a Material dropdown menu; destructive entries are red. */
export function ActionMenuItem({
  action,
  onSelect,
  label,
  trailingIcon,
}: ActionMenuItemProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <DropdownMenuItem
      enabled={!action.disabled}
      {...definedProps({
        elementColors: menuItemColors(theme, action.destructive),
      })}
      onClick={() => {
        onSelect(action.id);
      }}
    >
      <DropdownMenuItem.Text>
        {label ?? <Text>{action.title}</Text>}
      </DropdownMenuItem.Text>
      {trailingIcon ? (
        <DropdownMenuItem.TrailingIcon>
          {trailingIcon}
        </DropdownMenuItem.TrailingIcon>
      ) : null}
    </DropdownMenuItem>
  );
}
