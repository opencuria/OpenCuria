import type {
  CallToolResult,
  ContentBlock,
} from "@modelcontextprotocol/sdk/types.js";
import contract from "./contract.json" with { type: "json" };

export const VERSION = "0.3.14";
export const MAX_CODE_BYTES = 64 * 1024;
export const MAX_TEXT_BYTES = 64 * 1024;
export const MAX_IMAGE_BYTES = 4 * 1024 * 1024;
export const MAX_RESULT_BYTES = 6 * 1024 * 1024;
export const DEFAULT_TIMEOUT_MS = 30_000;
export const MAX_TIMEOUT_MS = 2_147_483_647;

export interface RuntimeContext {
  session_id: string;
  turn_id: string;
  generation?: number;
  input_generation?: number;
  epoch?: string;
  display?: string;
  xauthority?: string;
  dbus_session_bus_address?: string;
  screenshot_max_dimension?: number;
  request_meta?: Record<string, unknown> | undefined;
}

/** Arguments of one Linux driver operation (JSON-encoded on the way out). */
export type NativeArgs = Readonly<Record<string, unknown>>;
/** The JSON object a Linux driver operation answers with. */
export type NativeReply = Readonly<Record<string, unknown>>;
/** One request to the Linux driver. */
export type Native = (op: string, args?: NativeArgs) => Promise<NativeReply>;
/** Text output of the running JavaScript call, optionally on a named channel. */
export type Write = (value: unknown, name?: string) => void;

interface NativeRequest {
  op: string;
  args: NativeArgs;
}
export interface WorkerRequest {
  type: "execute";
  id: string;
  code: string;
  timeout: number;
  context: RuntimeContext;
}
/** What the supervisor sends the worker: code to run or a driver answer. */
export type SupervisorMessage =
  | WorkerRequest
  | { type: "native_result"; requestId: number; value: NativeReply }
  | { type: "native_result"; requestId: number; error: string };
export type WorkerEvent =
  | { type: "native"; id: string; requestId: number; request: NativeRequest }
  | {
      type: "content";
      id: string;
      content: ContentBlock;
      name?: string | undefined;
    }
  | {
      type: "done";
      id: string | undefined;
      error?: string | undefined;
      /** V8 ended the call at its timeout (never inferred from a message). */
      timedOut: boolean;
    };

export class CuaError extends Error {
  constructor(
    public code: string,
    message: string,
    public effectStatus = "none",
  ) {
    super(message);
  }
}

/** A plain object (not an array or null), as JSON objects decode. */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A run context from the backend: its session and turn identity are strings. */
export function isRuntimeContext(value: unknown): value is RuntimeContext {
  return (
    isRecord(value) &&
    typeof value["session_id"] === "string" &&
    typeof value["turn_id"] === "string"
  );
}

export function errorResult(error: unknown): CallToolResult {
  const message =
    error instanceof Error ? error.message : "Computer use failed";
  const code = error instanceof CuaError ? error.code : "COMPUTER_USE_ERROR";
  const effect_status =
    error instanceof CuaError ? error.effectStatus : "unknown";
  return {
    isError: true,
    content: [{ type: "text", text: message.slice(0, 4000) }],
    _meta: {
      "codex/nodeReplExecutionDurationMs": 0,
      computer_use: { code, effect_status },
    },
  };
}

/** Versioned agent-facing contract of the computer-only Linux reference. */
export const DOCUMENTATION = contract.documentation;
export const TOOLS = contract.tools;
