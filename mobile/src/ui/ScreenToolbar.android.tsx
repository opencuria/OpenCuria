import React from "react";
import { definedProps } from "./definedProps";
import type { ModalSearch } from "./ModalFrame.types";
import type { NativeMenuAction } from "./NativeMenu";
import { NativeToolbar } from "./NativeToolbar.android";
import { SearchField } from "./SearchField.android";
import { useTheme } from "./theme";

export interface ScreenToolbarProps {
  title: string;
  subtitle: string;
  showClose: boolean;
  navigationIcon?: "close" | "back" | undefined;
  onClose: () => void;
  /** Overflow menu entries; `selected` ones carry a checkmark. */
  actions?: NativeMenuAction[] | undefined;
  onAction?: ((id: string) => void) | undefined;
  search?: ModalSearch | undefined;
}

/**
 * The AppCompat toolbar of a screen on the chat's canvas, with its overflow
 * menu, and the docked search bar below it when the screen searches.
 */
export function ScreenToolbar({
  navigationIcon,
  actions,
  onAction,
  search,
  ...bar
}: ScreenToolbarProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <>
      {/* The native toolbar parses colors with Color.parseColor: hex only. */}
      <NativeToolbar
        {...bar}
        {...definedProps({ navigationIcon })}
        titleColor={theme.text}
        subtitleColor={theme.mutedText}
        surfaceColor={theme.background}
        tintColor={theme.text}
        menuItems={(actions ?? []).map((action) => ({
          id: action.id,
          title: action.title,
          enabled: !action.disabled,
          checked: Boolean(action.selected),
        }))}
        onMenuAction={({ nativeEvent }) => onAction?.(nativeEvent.id)}
        style={{ height: 56, width: "100%" }}
      />
      {search ? <SearchField search={search} /> : null}
    </>
  );
}
