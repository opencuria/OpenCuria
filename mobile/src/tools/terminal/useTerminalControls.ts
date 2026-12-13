// Interaction adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-terminal/LICENSE.
import {
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type RefObject,
} from "react";
import {
  KeyboardController,
  KeyboardEvents,
  useKeyboardState,
} from "react-native-keyboard-controller";
import * as Clipboard from "expo-clipboard";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import { KEY_ACCESSORY_HEIGHT } from "../KeyAccessoryBar";
import {
  resolveModifiedTerminalInput,
  type PendingModifier,
} from "./terminalInput";
import type { TerminalPasteSession } from "./terminalPaste";
import type { TerminalSession } from "./terminalSession";
import type { TerminalSurfaceHandle } from "./TerminalSurface";

const DEFAULT_TERMINAL_FONT_SIZE = 10.5;
const TERMINAL_FONT_SIZE_STEP = 0.5;
const MIN_TERMINAL_FONT_SIZE = 6;
const MAX_TERMINAL_FONT_SIZE = 14;

/** Text size for this app session (shared by every workspace terminal). */
let terminalFontSize = DEFAULT_TERMINAL_FONT_SIZE;

export type ToolbarAction =
  | { kind: "send"; key: string; label: string; data: string }
  | { kind: "clear"; key: string; label: string }
  | { kind: "paste"; key: string; label: string }
  | { kind: "modifier"; key: string; label: string; modifier: PendingModifier };

/** Keys a phone keyboard lacks; workspaces are Linux hosts (ctrl/alt). */
export const TOOLBAR: ToolbarAction[] = [
  { kind: "send", key: "up", label: "↑", data: "\u001b[A" },
  { kind: "send", key: "down", label: "↓", data: "\u001b[B" },
  { kind: "send", key: "left", label: "←", data: "\u001b[D" },
  { kind: "send", key: "right", label: "→", data: "\u001b[C" },
  { kind: "send", key: "esc", label: "esc", data: "\u001b" },
  { kind: "modifier", key: "ctrl", label: "ctrl", modifier: "ctrl" },
  { kind: "modifier", key: "alt", label: "alt", modifier: "meta" },
  { kind: "send", key: "tab", label: "tab", data: "\t" },
  { kind: "paste", key: "paste", label: "paste" },
  { kind: "clear", key: "clear", label: "clear" },
  { kind: "send", key: "tilde", label: "~", data: "~" },
  { kind: "send", key: "pipe", label: "|", data: "|" },
  { kind: "send", key: "slash", label: "/", data: "/" },
  { kind: "send", key: "dash", label: "-", data: "-" },
];

// `useKeyboardState` flips on willShow/didHide; the accessory must leave as
// soon as the keyboard starts hiding, so it follows the will-events.
let keyboardShowing = KeyboardController.isVisible();
function subscribeKeyboardShowing(onChange: () => void) {
  keyboardShowing = KeyboardController.isVisible();
  const willShow = KeyboardEvents.addListener("keyboardWillShow", () => {
    keyboardShowing = true;
    onChange();
  });
  const willHide = KeyboardEvents.addListener("keyboardWillHide", () => {
    keyboardShowing = false;
    onChange();
  });
  return () => {
    willShow.remove();
    willHide.remove();
  };
}
const getKeyboardShowing = () => keyboardShowing;

const dismissKeyboard = () => {
  void KeyboardController.dismiss().catch(() => undefined);
};

export interface TerminalKeyboard {
  /** The key accessory sits above the keyboard. */
  accessoryVisible: boolean;
  keyboardVisible: boolean;
  /** Space the keyboard and the accessory take from the surface. */
  surfaceBottom: number;
  /** Bumped to focus the native surface's keyboard. */
  focusRequest: number;
  show: () => void;
  dismiss: () => void;
}

/**
 * The keyboard of an active panel and its key accessory, which the dismiss
 * and show buttons flip ahead of the keyboard itself.
 */
export function useTerminalKeyboard(input: {
  active: boolean;
  isRunning: boolean;
  surfaceRef: RefObject<TerminalSurfaceHandle | null>;
}): TerminalKeyboard {
  const { active, isRunning, surfaceRef } = input;
  useEffect(() => {
    if (!active) dismissKeyboard();
  }, [active]);
  const keyboard = useKeyboardState((value) => ({
    height: value.height,
    isVisible: value.isVisible,
  }));
  const showing = useSyncExternalStore(
    subscribeKeyboardShowing,
    getKeyboardShowing,
  );
  const [accessory, setAccessory] = useState({ showing, dismissed: false });
  if (accessory.showing !== showing)
    setAccessory({ showing, dismissed: !showing });
  const [focusRequest, setFocusRequest] = useState(0);
  const accessoryVisible =
    active && isRunning && keyboard.isVisible && !accessory.dismissed;
  const keyboardHeight = active && keyboard.isVisible ? keyboard.height : 0;
  return {
    accessoryVisible,
    keyboardVisible: keyboard.isVisible,
    surfaceBottom:
      keyboardHeight + (accessoryVisible ? KEY_ACCESSORY_HEIGHT : 0),
    focusRequest,
    show: () => {
      if (!isRunning) return;
      setAccessory((current) => ({ ...current, dismissed: false }));
      setFocusRequest((current) => current + 1);
      surfaceRef.current?.focusKeyboard();
    },
    dismiss: () => {
      setAccessory((current) => ({ ...current, dismissed: true }));
      dismissKeyboard();
    },
  };
}

export interface TerminalKeys {
  /** ctrl or alt, armed for the next key. */
  pendingModifier: PendingModifier | null;
  /** Typed text, with an armed modifier applied. */
  write: (data: string) => void;
  pressKey: (action: ToolbarAction) => void;
}

/** Typing and the key accessory: modifiers, paste and clear. */
export function useTerminalKeys(
  session: TerminalSession,
  pasteSession: TerminalPasteSession,
): TerminalKeys {
  const [pendingModifier, setPendingModifier] =
    useState<PendingModifier | null>(null);
  const paste = () =>
    pasteSession.paste({
      readText: Clipboard.getStringAsync,
      write: (data) => Promise.resolve(session.write(data)),
      onReadError: () => undefined,
    });
  const write = (data: string) => {
    if (pendingModifier === null) {
      session.write(data);
      return;
    }
    setPendingModifier(null);
    const resolved = resolveModifiedTerminalInput({
      data,
      modifier: pendingModifier,
      hostPlatform: "linux",
    });
    if (resolved.kind === "paste") void paste();
    else session.write(resolved.data);
  };
  const pressKey = (action: ToolbarAction) => {
    if (action.kind === "modifier") {
      setPendingModifier((current) =>
        current === action.modifier ? null : action.modifier,
      );
      return;
    }
    if (action.kind === "send") {
      write(action.data);
      return;
    }
    setPendingModifier(null);
    if (action.kind === "clear") session.clear();
    else void paste();
  };
  return { pendingModifier, write, pressKey };
}

function nextFontSize(current: number, direction: 1 | -1): number {
  return Math.min(
    MAX_TERMINAL_FONT_SIZE,
    Math.max(
      MIN_TERMINAL_FONT_SIZE,
      current + direction * TERMINAL_FONT_SIZE_STEP,
    ),
  );
}

/** The options menu: text size, adding the visible output, clear, restart. */
function menuActions(
  fontSize: number,
  isRunning: boolean,
  canAttach: boolean,
): NativeMenuAction[] {
  const attach: NativeMenuAction[] = canAttach
    ? [
        {
          id: "attach",
          title: "Add visible output to chat",
          symbol: "text.bubble",
          disabled: !isRunning,
        },
      ]
    : [];
  return [
    {
      id: "font-decrease",
      title: `Smaller text (${nextFontSize(fontSize, -1).toFixed(1)} pt)`,
      symbol: "textformat.size.smaller",
      disabled: fontSize <= MIN_TERMINAL_FONT_SIZE,
    },
    {
      id: "font-increase",
      title: `Larger text (${nextFontSize(fontSize, 1).toFixed(1)} pt)`,
      symbol: "textformat.size.larger",
      disabled: fontSize >= MAX_TERMINAL_FONT_SIZE,
    },
    ...attach,
    { id: "clear", title: "Clear", symbol: "eraser", disabled: !isRunning },
    {
      id: "restart",
      title: "Restart terminal",
      symbol: "arrow.clockwise",
      destructive: true,
    },
  ];
}

export interface TerminalMenu {
  actions: NativeMenuAction[];
  select: (id: string) => void;
  fontSize: number;
  /** Bumped to capture the visible output; 0 once it arrived. */
  captureRequest: number;
  captured: () => void;
}

export function useTerminalMenu(input: {
  session: TerminalSession;
  isRunning: boolean;
  canAttach: boolean;
}): TerminalMenu {
  const { session, isRunning, canAttach } = input;
  const [fontSize, setFontSize] = useState(terminalFontSize);
  const [captureRequest, setCaptureRequest] = useState(0);
  const captureSequence = useRef(0);
  const changeFontSize = (direction: 1 | -1) => {
    const next = nextFontSize(fontSize, direction);
    terminalFontSize = next;
    setFontSize(next);
  };
  const handlers: Partial<Record<string, () => void>> = {
    "font-decrease": () => {
      changeFontSize(-1);
    },
    "font-increase": () => {
      changeFontSize(1);
    },
    clear: () => {
      session.clear();
    },
    restart: () => {
      session.restart();
    },
    attach: () => {
      dismissKeyboard();
      captureSequence.current += 1;
      setCaptureRequest(captureSequence.current);
    },
  };
  return {
    actions: menuActions(fontSize, isRunning, canAttach),
    select: (id) => handlers[id]?.(),
    fontSize,
    captureRequest,
    captured: () => {
      setCaptureRequest(0);
    },
  };
}
