import {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type { TextInput } from "react-native";
import {
  KeyboardController,
  useKeyboardState,
} from "react-native-keyboard-controller";
import {
  HeldModifiers,
  PointerInput,
  sendKey,
  type Inject,
} from "./desktopInput";
import {
  DESKTOP_ACCESSORY_KEYS,
  DESKTOP_KEYS,
  KEYBOARD_SENTINEL,
  diffKeyboardInput,
  type KeyboardInputAction,
} from "./desktopKeys";
import type { PointerMirror } from "./pointerMirror";
import { keyCommand, textCommand } from "./viewerBridge";

interface InputOptions {
  inject: Inject;
  pointer: PointerMirror;
  canControl: boolean;
  /** The panel is shown; the keyboard closes when it is not. */
  active: boolean;
  fullscreen: boolean;
}

/** Sends what the hidden input's diff produced, with the held modifiers. */
function sendInput(
  inject: Inject,
  modifiers: HeldModifiers,
  actions: KeyboardInputAction[],
): void {
  if (actions.length === 0) return;
  const held = modifiers.consume();
  for (const action of actions) {
    if (action.kind === "text") inject(textCommand(action.text, held));
    else
      for (let index = 0; index < action.count; index += 1)
        inject(keyCommand(action.key, held));
  }
}

/** Shows the keyboard for the hidden input (again, after a system hide). */
function focusInput(input: TextInput | null, refocus: () => void): void {
  if (!input) return;
  // A keyboard hidden by the system (back gesture) leaves the input
  // focused, and focusing it again would not bring the keyboard back.
  if (input.isFocused()) {
    input.blur();
    setTimeout(refocus, 60);
  } else input.focus();
}

/**
 * The hidden keyboard input: an uncontrolled input whose edits are diffed
 * against the previous text. Resetting it while typing would race the
 * keyboard, so it is only replaced (remounted with the sentinel) once the
 * keyboard has closed.
 */
function useHiddenKeyboard(
  { inject, canControl, active, fullscreen }: InputOptions,
  modifiers: HeldModifiers,
) {
  const inputRef = useRef<TextInput>(null);
  const inputText = useRef(KEYBOARD_SENTINEL);
  const [inputGeneration, setInputGeneration] = useState(0);
  const [inputFocused, setInputFocused] = useState(false);
  const keyboard = useKeyboardState((state) => ({
    height: state.height,
    isVisible: state.isVisible,
  }));
  const send = (actions: KeyboardInputAction[]) => {
    if (canControl) sendInput(inject, modifiers, actions);
  };
  useEffect(() => {
    if (!active || !canControl || fullscreen) inputRef.current?.blur();
  }, [active, canControl, fullscreen]);
  return {
    ...{ inputRef, inputGeneration, setInputFocused, keyboard },
    keyboardOpen: active && !fullscreen && inputFocused && keyboard.isVisible,
    onChangeText: (text: string) => {
      const actions = diffKeyboardInput(text, inputText.current);
      inputText.current = text;
      send(actions);
    },
    // Backspace in an emptied input changes no text; the key press still arrives.
    onKeyPress: (key: string) => {
      if (key === "Backspace" && inputText.current === "")
        send([{ kind: "key", key: DESKTOP_KEYS.backspace, count: 1 }]);
    },
    onInputBlur: () => {
      setInputFocused(false);
      inputText.current = KEYBOARD_SENTINEL;
      setInputGeneration((value) => value + 1);
    },
    showKeyboard: () => {
      if (!canControl) return;
      focusInput(inputRef.current, () => inputRef.current?.focus());
    },
    dismissKeyboard: () => {
      inputRef.current?.blur();
      void KeyboardController.dismiss().catch(() => undefined);
    },
  };
}

/**
 * Input sent to the viewer page: pointer moves and scrolls batched per
 * frame, clicks and drags, the hidden keyboard input and accessory keys, and
 * the modifiers held for the next input.
 */
export function useDesktopInput(options: InputOptions) {
  const { inject, pointer, canControl } = options;
  const [modifiers] = useState(() => new HeldModifiers());
  const { held } = useSyncExternalStore(
    modifiers.subscribe,
    modifiers.getSnapshot,
    modifiers.getSnapshot,
  );
  const input = useMemo(
    () => new PointerInput(inject, pointer, modifiers),
    [inject, pointer, modifiers],
  );
  useEffect(() => {
    if (!canControl) input.releaseButton();
  }, [canControl, input]);
  useEffect(
    () => () => {
      input.dispose();
    },
    [input],
  );
  const keyboard = useHiddenKeyboard(options, modifiers);
  return {
    modifiers: held,
    onMove: input.move,
    onScroll: input.scroll,
    click: input.click,
    setLeftButton: input.setLeftButton,
    tapAt: input.tapAt,
    sendKey: (key: Parameters<typeof sendKey>[2]) => {
      sendKey(inject, modifiers, key);
    },
    ...keyboard,
    onAccessoryKey: (id: string) => {
      const entry = DESKTOP_ACCESSORY_KEYS.find((item) => item.id === id);
      if (!entry) return;
      if (entry.kind === "modifier") modifiers.toggle(entry.modifier);
      else sendKey(inject, modifiers, entry.key);
    },
  };
}
