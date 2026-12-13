// Adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-terminal/LICENSE.
import type { ComponentType, Ref } from "react";
import type { NativeSyntheticEvent, ViewProps } from "react-native";
import { requireNativeView } from "expo";
import { isRecord } from "@opencuria/chat-core/records";

const NATIVE_TERMINAL_MODULE_NAME = "OpenCuriaTerminalSurface";

export interface NativeTerminalSurfaceProps extends ViewProps {
  readonly ref?: Ref<NativeTerminalSurfaceHandle>;
  readonly appearanceScheme?: "light" | "dark";
  readonly autoFocus?: boolean;
  readonly readOnly?: boolean;
  readonly focusRequest?: number;
  readonly captureRequest?: number | undefined;
  readonly onCapture?: (
    event: NativeSyntheticEvent<{ readonly text: string }>,
  ) => void;
  readonly themeConfig?: string;
  readonly backgroundColor?: string;
  readonly foregroundColor?: string;
  readonly mutedForegroundColor?: string;
  readonly terminalKey: string;
  readonly initialBuffer: string;
  readonly fontSize: number;
  /** `[cols, rows]` of the shared PTY, or empty before one is known. */
  readonly sharedGrid?: readonly number[];
  readonly onInput?: (
    event: NativeSyntheticEvent<{ readonly data: string }>,
  ) => void;
  readonly onResize?: (
    event: NativeSyntheticEvent<{
      readonly cols: number;
      readonly rows: number;
    }>,
  ) => void;
}

export interface NativeTerminalSurfaceHandle {
  readonly writeOutput: (data: string, reset: boolean) => Promise<void>;
}

let cachedView: ComponentType<NativeTerminalSurfaceProps> | undefined;
let resolutionFailed = false;

/** Expo's config of the terminal view, or null where it has none. */
function terminalViewConfig(): unknown {
  const expo: unknown = Reflect.get(globalThis, "expo");
  if (!isRecord(expo)) return null;
  const getViewConfig = expo["getViewConfig"];
  if (typeof getViewConfig !== "function") return null;
  try {
    const config: unknown = Reflect.apply(getViewConfig, expo, [
      NATIVE_TERMINAL_MODULE_NAME,
    ]);
    return config;
  } catch {
    // Outside native builds Expo's polyfill throws "Method not implemented".
    return null;
  }
}

/** The libghostty view, or null where the native module is absent (web, tests). */
export function resolveNativeTerminalSurfaceView(): ComponentType<NativeTerminalSurfaceProps> | null {
  if (cachedView) return cachedView;
  if (resolutionFailed || terminalViewConfig() == null) return null;
  try {
    cachedView = requireNativeView<NativeTerminalSurfaceProps>(
      NATIVE_TERMINAL_MODULE_NAME,
    );
  } catch {
    resolutionFailed = true;
    return null;
  }
  return cachedView;
}

export function hasNativeTerminalSurface(): boolean {
  return resolveNativeTerminalSurfaceView() !== null;
}
