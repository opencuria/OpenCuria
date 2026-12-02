import React, { useEffect, useRef, useState } from "react";
import { TextInput } from "react-native";
import {
  KeyboardController,
  useKeyboardState,
} from "react-native-keyboard-controller";
import { lightTapHaptic } from "../../platform/haptics";
import type { MouseButton } from "./DesktopTrackpad";
import {
  DESKTOP_ACCESSORY_KEYS,
  DESKTOP_KEYS,
  KEYBOARD_SENTINEL,
  diffKeyboardInput,
  modifiersOf,
  type DesktopModifier,
  type KeyboardInputAction,
} from "./desktopKeys";
import {
  NO_MODIFIERS,
  keyCommand,
  pointerCommand,
  scrollCommand,
  textCommand,
  type DesktopKey,
  type DesktopModifiers,
} from "./viewerBridge";

/**
 * Input sent to the viewer page: pointer moves and scrolls batched per
 * frame, clicks and drags, the hidden keyboard input and accessory keys, and
 * the modifiers held for the next input.
 */
export function useDesktopInput({
  inject,
  pointer,
  setPointer,
  canControl,
  active,
  fullscreen,
}: {
  inject: (script: string) => void;
  pointer: React.RefObject<{ x: number; y: number }>;
  setPointer: (x: number, y: number) => void;
  canControl: boolean;
  /** The panel is shown; the keyboard closes when it is not. */
  active: boolean;
  fullscreen: boolean;
}) {
  const [modifiers, setModifiers] = useState<ReadonlySet<DesktopModifier>>(
    () => new Set(),
  );
  const modifiersRef = useRef(modifiers);
  modifiersRef.current = modifiers;
  const consumeModifiers = (): DesktopModifiers => {
    const current = modifiersRef.current;
    if (current.size === 0) return NO_MODIFIERS;
    modifiersRef.current = new Set();
    setModifiers(modifiersRef.current);
    return modifiersOf(current);
  };

  const buttons = useRef(0);
  const dragModifiers = useRef<DesktopModifiers>(NO_MODIFIERS);
  const pendingMove = useRef<{ x: number; y: number } | null>(null);
  const pendingScroll = useRef({ x: 0, y: 0 });
  const frame = useRef<number | null>(null);
  const flush = () => {
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
    const move = pendingMove.current;
    pendingMove.current = null;
    if (move)
      inject(
        pointerCommand(
          move.x,
          move.y,
          buttons.current,
          buttons.current ? dragModifiers.current : NO_MODIFIERS,
        ),
      );
    const scroll = pendingScroll.current;
    if (scroll.x || scroll.y) {
      pendingScroll.current = { x: 0, y: 0 };
      inject(
        scrollCommand(pointer.current.x, pointer.current.y, scroll.x, scroll.y),
      );
    }
  };
  const schedule = () => {
    if (frame.current === null) frame.current = requestAnimationFrame(flush);
  };
  const onMove = (x: number, y: number) => {
    pointer.current = { x, y };
    pendingMove.current = { x, y };
    schedule();
  };
  const onScroll = (deltaX: number, deltaY: number) => {
    pendingScroll.current = {
      x: pendingScroll.current.x + deltaX,
      y: pendingScroll.current.y + deltaY,
    };
    schedule();
  };
  // The trackpad gives its own haptic feedback (click, grab).
  const click = (button: MouseButton) => {
    flush();
    const mask = button === "left" ? 1 : 2;
    const { x, y } = pointer.current;
    const held = consumeModifiers();
    inject(pointerCommand(x, y, mask, held));
    inject(pointerCommand(x, y, 0, held));
  };
  const setLeftButton = (down: boolean) => {
    flush();
    if (down === (buttons.current === 1)) return;
    if (down) dragModifiers.current = consumeModifiers();
    buttons.current = down ? 1 : 0;
    inject(
      pointerCommand(
        pointer.current.x,
        pointer.current.y,
        buttons.current,
        dragModifiers.current,
      ),
    );
    if (!down) dragModifiers.current = NO_MODIFIERS;
  };
  const tapAt = (x: number, y: number) => {
    setPointer(x, y);
    pendingMove.current = { x, y };
    click("left");
    lightTapHaptic();
  };
  // A drag must never outlive the panel's control of the desktop.
  useEffect(() => {
    if (canControl || !buttons.current) return;
    buttons.current = 0;
    inject(pointerCommand(pointer.current.x, pointer.current.y, 0));
  }, [canControl, inject]);
  useEffect(
    () => () => {
      if (frame.current !== null) cancelAnimationFrame(frame.current);
    },
    [],
  );

  const sendKey = (key: DesktopKey, count = 1) => {
    const held = consumeModifiers();
    for (let index = 0; index < count; index += 1)
      inject(keyCommand(key, held));
  };

  // --- Keyboard ---
  const inputRef = useRef<TextInput>(null);
  // An uncontrolled hidden input: each edit is diffed against the previous
  // text. Resetting it while typing would race the keyboard, so it is only
  // replaced (remounted with the sentinel) once the keyboard has closed.
  const inputText = useRef(KEYBOARD_SENTINEL);
  const [inputGeneration, setInputGeneration] = useState(0);
  const [inputFocused, setInputFocused] = useState(false);
  const keyboard = useKeyboardState((state) => ({
    height: state.height,
    isVisible: state.isVisible,
  }));
  const keyboardOpen =
    active && !fullscreen && inputFocused && keyboard.isVisible;
  const sendInput = (actions: KeyboardInputAction[]) => {
    if (!canControl || actions.length === 0) return;
    const held = consumeModifiers();
    for (const action of actions) {
      if (action.kind === "text") inject(textCommand(action.text, held));
      else
        for (let index = 0; index < action.count; index += 1)
          inject(keyCommand(action.key, held));
    }
  };
  const onChangeText = (text: string) => {
    const actions = diffKeyboardInput(text, inputText.current);
    inputText.current = text;
    sendInput(actions);
  };
  // Backspace in an emptied input changes no text; the key press still arrives.
  const onKeyPress = (key: string) => {
    if (key === "Backspace" && inputText.current === "")
      sendInput([{ kind: "key", key: DESKTOP_KEYS.backspace, count: 1 }]);
  };
  const onInputBlur = () => {
    setInputFocused(false);
    inputText.current = KEYBOARD_SENTINEL;
    setInputGeneration((value) => value + 1);
  };
  const showKeyboard = () => {
    const input = inputRef.current;
    if (!canControl || !input) return;
    // A keyboard hidden by the system (back gesture) leaves the input
    // focused, and focusing it again would not bring the keyboard back.
    if (input.isFocused()) {
      input.blur();
      setTimeout(() => inputRef.current?.focus(), 60);
    } else input.focus();
  };
  const dismissKeyboard = () => {
    inputRef.current?.blur();
    void KeyboardController.dismiss().catch(() => undefined);
  };
  useEffect(() => {
    if (!active || !canControl || fullscreen) inputRef.current?.blur();
  }, [active, canControl, fullscreen]);

  const onAccessoryKey = (id: string) => {
    const entry = DESKTOP_ACCESSORY_KEYS.find((item) => item.id === id);
    if (!entry) return;
    if (entry.kind === "modifier") toggleModifier(entry.modifier);
    else sendKey(entry.key);
  };

  function toggleModifier(modifier: DesktopModifier) {
    const next = new Set(modifiersRef.current);
    if (next.has(modifier)) next.delete(modifier);
    else next.add(modifier);
    modifiersRef.current = next;
    setModifiers(next);
  }

  return {
    modifiers,
    onMove,
    onScroll,
    click,
    setLeftButton,
    tapAt,
    sendKey,
    inputRef,
    inputGeneration,
    setInputFocused,
    keyboard,
    keyboardOpen,
    onChangeText,
    onKeyPress,
    onInputBlur,
    showKeyboard,
    dismissKeyboard,
    onAccessoryKey,
  };
}
