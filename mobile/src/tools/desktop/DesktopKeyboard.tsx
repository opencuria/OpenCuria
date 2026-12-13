import React, { type RefObject } from "react";
import { Platform, StyleSheet, TextInput, View } from "react-native";
import { Keyboard } from "lucide-react-native";
import { IconButton } from "../../ui/controls";
import { useTheme } from "../../ui/theme";
import { KeyAccessoryBar } from "../KeyAccessoryBar";
import {
  DESKTOP_ACCESSORY_KEYS,
  DESKTOP_KEYS,
  KEYBOARD_SENTINEL,
} from "./desktopKeys";
import { GAP } from "./desktopLayout";
import type { useDesktopInput } from "./useDesktopInput";

const KEYBOARD_BUTTON_SIZE = 52;

/** The input's state and handlers; its ref is passed on its own. */
type DesktopInput = Omit<ReturnType<typeof useDesktopInput>, "inputRef">;

/**
 * The hidden input the system keyboard types into; its edits are sent to the
 * desktop (Return as Enter).
 */
export function DesktopKeyboardInput({
  input,
  inputRef,
  canControl,
}: {
  input: DesktopInput;
  inputRef: RefObject<TextInput | null>;
  canControl: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <TextInput
      key={input.inputGeneration}
      ref={inputRef}
      defaultValue={KEYBOARD_SENTINEL}
      onChangeText={input.onChangeText}
      onKeyPress={(event) => {
        input.onKeyPress(event.nativeEvent.key);
      }}
      onSubmitEditing={() => {
        if (canControl) input.sendKey(DESKTOP_KEYS.enter);
      }}
      submitBehavior="submit"
      onFocus={() => {
        input.setInputFocused(true);
      }}
      onBlur={input.onInputBlur}
      autoCorrect={false}
      spellCheck={false}
      autoCapitalize="none"
      autoComplete="off"
      importantForAutofill="no"
      textContentType="none"
      smartInsertDelete={false}
      keyboardType={Platform.OS === "android" ? "visible-password" : "default"}
      keyboardAppearance={theme.scheme}
      returnKeyType="default"
      caretHidden
      contextMenuHidden
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      style={styles.hiddenInput}
      testID="desktop-keyboard-input"
    />
  );
}

/** Desktop keys (modifiers, arrows, Esc) above the open keyboard. */
function DesktopKeyBar({ input }: { input: DesktopInput }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <KeyAccessoryBar
      keys={DESKTOP_ACCESSORY_KEYS.map((entry) => ({
        id: entry.id,
        label: entry.label,
        selected:
          entry.kind === "modifier" && input.modifiers.has(entry.modifier),
        uppercase: /^[a-z ]+$/.test(entry.label),
      }))}
      onPress={input.onAccessoryKey}
      onDismiss={input.dismissKeyboard}
      background={theme.background}
      foreground={theme.text}
      testIDPrefix="desktop"
    />
  );
}

/**
 * The keyboard's controls: the key bar while it is open, else a floating
 * button that opens it.
 */
export function DesktopKeyControls({
  input,
  shown,
  bottomInset,
}: {
  input: DesktopInput;
  /** The panel is shown in control of the desktop and not full screen. */
  shown: boolean;
  bottomInset: number;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (!shown) return null;
  if (input.keyboardOpen) return <DesktopKeyBar input={input} />;
  if (input.keyboard.isVisible) return null;
  return (
    <View
      style={[styles.keyboardButton, { bottom: bottomInset + GAP + 10 }]}
      pointerEvents="box-none"
    >
      <IconButton
        label="Show keyboard"
        symbol="keyboard"
        icon={<Keyboard size={20} color={theme.text} />}
        tone="floating"
        size={KEYBOARD_BUTTON_SIZE}
        onPress={input.showKeyboard}
        testID="desktop-show-keyboard"
      />
    </View>
  );
}

const styles = StyleSheet.create({
  hiddenInput: {
    position: "absolute",
    width: 1,
    height: 1,
    left: -100,
    top: 0,
    opacity: 0,
  },
  keyboardButton: { position: "absolute", right: GAP + 10 },
});
