import React, { useRef } from "react";
import {
  Host,
  Icon,
  IconButton,
  Shape,
  Text,
  TextField,
  useNativeState,
  type TextFieldRef,
} from "@expo/ui/jetpack-compose";
import {
  fillMaxWidth,
  padding,
  semantics,
  type ModifierConfig,
} from "@expo/ui/jetpack-compose/modifiers";
import { bundledIcon } from "./androidIcons";
import type { ModalSearch } from "./ModalFrame.types";
import { useTheme, type OpenCuriaTheme } from "./theme";
import { definedProps } from "./definedProps";
import { useNativeTextSync } from "./useNativeTextSync";

const TRANSPARENT = "#00000000";

/** A monochrome pill: neutral fill, no indicator line, ink cursor. */
function pillColors(theme: OpenCuriaTheme) {
  return {
    focusedContainerColor: theme.controlFill,
    unfocusedContainerColor: theme.controlFill,
    focusedIndicatorColor: TRANSPARENT,
    unfocusedIndicatorColor: TRANSPARENT,
    cursorColor: theme.text,
    focusedTextColor: theme.text,
    unfocusedTextColor: theme.text,
    focusedPlaceholderColor: theme.mutedText,
    unfocusedPlaceholderColor: theme.mutedText,
    focusedLeadingIconColor: theme.mutedText,
    unfocusedLeadingIconColor: theme.mutedText,
    focusedTrailingIconColor: theme.mutedText,
    unfocusedTrailingIconColor: theme.mutedText,
  };
}

/**
 * Search below the toolbar of sheets and settings pages: a monochrome filled
 * pill instead of the seed-tinted Material search bar.
 */
export function SearchField({
  search,
  accessibilityLabel,
  autoFocus,
  modifiers = [fillMaxWidth(), padding(16, 4, 16, 8)],
}: {
  search: ModalSearch;
  /** Spoken name; defaults to the placeholder. */
  accessibilityLabel?: string;
  autoFocus?: boolean;
  /** Size and outer padding; full width below a toolbar by default. */
  modifiers?: ModifierConfig[];
}): React.JSX.Element {
  const { theme } = useTheme();
  const text = useNativeState(search.value);
  const change = useNativeTextSync(text, search.value, search.onChange);
  const field = useRef<TextFieldRef>(null);
  return (
    <Host
      matchContents={{ vertical: true }}
      colorScheme={theme.scheme}
      seedColor={theme.seed}
      ignoreSafeAreaKeyboardInsets
    >
      <TextField
        ref={field}
        value={text}
        {...definedProps({ autoFocus })}
        singleLine
        shape={Shape.Pill({})}
        colors={pillColors(theme)}
        textSelectionColors={{
          handleColor: theme.text,
          backgroundColor: theme.separator,
        }}
        keyboardOptions={{
          capitalization: "none",
          autoCorrectEnabled: false,
          imeAction: "search",
        }}
        keyboardActions={{ onSearch: () => void field.current?.blur() }}
        onValueChange={change}
        modifiers={[
          ...modifiers,
          semantics({
            contentDescription: accessibilityLabel ?? search.placeholder,
          }),
        ]}
      >
        <TextField.LeadingIcon>
          <Icon source={bundledIcon("magnifyingglass")} size={24} />
        </TextField.LeadingIcon>
        <TextField.Placeholder>
          <Text>{search.placeholder}</Text>
        </TextField.Placeholder>
        {search.value ? (
          <TextField.TrailingIcon>
            <IconButton
              onClick={() => {
                text.set("");
                change("");
              }}
              colors={{ contentColor: theme.mutedText }}
              modifiers={[semantics({ contentDescription: "Clear search" })]}
            >
              <Icon source={bundledIcon("xmark")} size={24} />
            </IconButton>
          </TextField.TrailingIcon>
        ) : null}
      </TextField>
    </Host>
  );
}
