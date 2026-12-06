// Adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-terminal/LICENSE.
import React, {
  memo,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ComponentType,
  type Ref,
  type RefObject,
} from "react";
import {
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
  type LayoutChangeEvent,
  type NativeSyntheticEvent,
  type StyleProp,
  type ViewStyle,
} from "react-native";
import {
  resolveNativeTerminalSurfaceView,
  type NativeTerminalSurfaceHandle,
  type NativeTerminalSurfaceProps,
} from "./nativeTerminalModule";
import { plainTerminalText } from "./terminalText";
import { buildGhosttyThemeConfig, type TerminalTheme } from "./terminalTheme";
import type { TerminalSession } from "./terminalSession";

export interface TerminalSurfaceHandle {
  /** The text fallback focuses its input; the native view follows `keyboardFocusRequest`. */
  readonly focusKeyboard: () => void;
}

export interface TerminalSurfaceProps {
  readonly ref?: Ref<TerminalSurfaceHandle>;
  readonly session: TerminalSession;
  readonly terminalKey: string;
  readonly fontSize: number;
  readonly theme: TerminalTheme;
  readonly scheme: "light" | "dark";
  readonly isRunning: boolean;
  readonly autoFocus?: boolean;
  readonly keyboardFocusRequest?: number;
  readonly captureRequest?: number;
  readonly onCapture?: (text: string) => void;
  readonly onInput: (data: string) => void;
  readonly onResize: (size: {
    readonly cols: number;
    readonly rows: number;
  }) => void;
  readonly style?: StyleProp<ViewStyle>;
}

const MONO = Platform.OS === "ios" ? "Menlo" : "monospace";

function estimateGridSize(input: {
  readonly width: number;
  readonly height: number;
  readonly fontSize: number;
}): { readonly cols: number; readonly rows: number } {
  const cellWidth = input.fontSize * 0.62;
  const cellHeight = input.fontSize * 1.35;
  return {
    cols: Math.max(20, Math.min(400, Math.floor(input.width / cellWidth))),
    rows: Math.max(5, Math.min(200, Math.floor(input.height / cellHeight))),
  };
}

/** Plain text where the native terminal view is absent (web, tests). */
function useFallbackBuffer(session: TerminalSession): string {
  // Output repaints at most once a frame; a new shell or clear at once.
  const subscribe = useCallback(
    (changed: () => void) => {
      let frame: number | null = null;
      const stopOutput = session.onOutput(() => {
        if (frame !== null) return;
        frame = requestAnimationFrame(() => {
          frame = null;
          changed();
        });
      });
      const stopSession = session.subscribe(changed);
      return () => {
        stopOutput();
        stopSession();
        if (frame !== null) cancelAnimationFrame(frame);
      };
    },
    [session],
  );
  const history = useSyncExternalStore(subscribe, () => session.getHistory());
  return useMemo(() => plainTerminalText(history), [history]);
}

/** A line input and Ctrl-C for the text fallback. */
function FallbackInput({
  inputRef,
  isRunning,
  theme,
  onInput,
}: {
  inputRef: RefObject<TextInput | null>;
  isRunning: boolean;
  theme: TerminalTheme;
  onInput: (data: string) => void;
}): React.JSX.Element {
  return (
    <View style={[styles.fallbackInput, { borderTopColor: theme.border }]}>
      <TextInput
        ref={inputRef}
        autoCapitalize="none"
        autoCorrect={false}
        submitBehavior="submit"
        editable={isRunning}
        placeholder="Type and press return"
        placeholderTextColor={theme.mutedForeground}
        returnKeyType="send"
        style={[
          styles.fill,
          { color: theme.foreground, fontFamily: MONO, padding: 0 },
        ]}
        onSubmitEditing={(event) => {
          const text = event.nativeEvent.text;
          // Terminal Enter is CR. LF is Ctrl+J and raw-mode TUIs can treat it as J.
          if (text.length > 0) onInput(`${text}\r`);
          inputRef.current?.clear();
        }}
      />
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Send Ctrl-C"
        disabled={!isRunning}
        onPress={() => {
          onInput("\u0003");
        }}
        style={({ pressed }) => [
          styles.ctrlC,
          {
            backgroundColor: theme.border,
            opacity: !isRunning ? 0.35 : pressed ? 0.65 : 1,
          },
        ]}
      >
        <Text
          style={{ color: theme.foreground, fontSize: 12, fontWeight: "700" }}
        >
          Ctrl-C
        </Text>
      </Pressable>
    </View>
  );
}

const FallbackTerminalSurface = memo(function FallbackTerminalSurface({
  ref,
  ...props
}: TerminalSurfaceProps) {
  const inputRef = useRef<TextInput>(null);
  const buffer = useFallbackBuffer(props.session);
  const { theme, fontSize } = props;

  useImperativeHandle(ref, () => ({
    focusKeyboard: () => {
      inputRef.current?.blur();
      requestAnimationFrame(() => inputRef.current?.focus());
    },
  }));

  return (
    <View
      style={[
        styles.fallback,
        { backgroundColor: theme.background },
        props.style,
      ]}
      onLayout={(event: LayoutChangeEvent) => {
        const { width, height } = event.nativeEvent.layout;
        props.onResize(estimateGridSize({ width, height, fontSize }));
      }}
    >
      <ScrollView
        style={styles.fill}
        contentContainerStyle={styles.fallbackContent}
      >
        <Text
          selectable
          style={{
            color: theme.foreground,
            fontFamily: MONO,
            fontSize,
            lineHeight: Math.round(fontSize * 1.35),
          }}
        >
          {buffer || "$ "}
        </Text>
      </ScrollView>
      <FallbackInput
        inputRef={inputRef}
        isRunning={props.isRunning}
        theme={theme}
        onInput={props.onInput}
      />
    </View>
  );
});

/**
 * libghostty terminal surface (Metal on iOS, libghostty-vt + Canvas on
 * Android). Output is streamed in order from the session; a remount replays
 * the retained history first.
 */
function nativeTerminalSurface(
  NativeView: ComponentType<NativeTerminalSurfaceProps>,
) {
  return memo(function NativeTerminalSurface(props: TerminalSurfaceProps) {
    const nativeRef = useRef<NativeTerminalSurfaceHandle>(null);
    const [nativeReady, setNativeReady] = useState(false);
    const { session, onInput, onResize } = props;
    const generation = useSyncExternalStore(
      session.subscribe,
      () => session.getSnapshot().generation,
    );

    useEffect(() => {
      const view = nativeRef.current;
      if (!nativeReady || !view) return;
      // Writes are asynchronous native calls; a chain keeps their order.
      let queue: Promise<void> = Promise.resolve();
      let live = true;
      const write = (data: string, reset: boolean) => {
        queue = queue
          .then(() => (live ? view.writeOutput(data, reset) : undefined))
          .catch(() => undefined);
      };
      write(session.getHistory(), true);
      const stop = session.onOutput((data) => {
        write(data, false);
      });
      return () => {
        live = false;
        stop();
      };
    }, [generation, nativeReady, session]);

    return (
      <View style={props.style}>
        <NativeView
          ref={nativeRef}
          appearanceScheme={props.scheme}
          autoFocus={props.autoFocus ?? true}
          readOnly={false}
          backgroundColor={props.theme.background}
          foregroundColor={props.theme.foreground}
          mutedForegroundColor={props.theme.mutedForeground}
          focusRequest={props.isRunning ? (props.keyboardFocusRequest ?? 0) : 0}
          terminalKey={props.terminalKey}
          initialBuffer=""
          fontSize={props.fontSize}
          sharedGrid={[]}
          style={styles.fill}
          themeConfig={buildGhosttyThemeConfig(props.theme)}
          captureRequest={props.captureRequest}
          onCapture={(event) => props.onCapture?.(event.nativeEvent.text)}
          onInput={(event: NativeSyntheticEvent<{ readonly data: string }>) => {
            if (props.isRunning) onInput(event.nativeEvent.data);
          }}
          onResize={(
            event: NativeSyntheticEvent<{
              readonly cols: number;
              readonly rows: number;
            }>,
          ) => {
            // The first grid event comes from the mounted native surface.
            setNativeReady(true);
            onResize({
              cols: event.nativeEvent.cols,
              rows: event.nativeEvent.rows,
            });
          }}
        />
      </View>
    );
  });
}

/** Resolved once: the native view exists for the app's whole run or not at all. */
const NativeTerminalView = resolveNativeTerminalSurfaceView();

/** The native terminal, or a plain text fallback where it is absent. */
export const TerminalSurface = NativeTerminalView
  ? nativeTerminalSurface(NativeTerminalView)
  : FallbackTerminalSurface;

const styles = StyleSheet.create({
  fill: { flex: 1 },
  fallback: { flex: 1, overflow: "hidden" },
  fallbackContent: { padding: 10, paddingBottom: 16 },
  fallbackInput: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    padding: 8,
    borderTopWidth: StyleSheet.hairlineWidth,
  },
  ctrlC: { paddingHorizontal: 10, paddingVertical: 6, borderRadius: 8 },
});
