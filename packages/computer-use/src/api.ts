import { setTimeout as sleep } from "node:timers/promises";
import { bindApp } from "./app.js";
import {
  DOCUMENTATION,
  type Native,
  type NativeReply,
  type Write,
} from "./protocol.js";
import { appsOf, windowsOf } from "./replies.js";
import { describe, type ObservationOptions } from "./tree.js";
import {
  appLine,
  single,
  windowLine,
  windowMatches,
  type WindowInfo,
  type WindowQuery,
} from "./windowMatching.js";
import { createWindows } from "./windows.js";

type InventoryOperation = "inventory" | "windows" | "apps";

function inventoryLines(
  op: InventoryOperation,
  reply: NativeReply,
  value: unknown,
): string[] {
  if (op === "windows") return windowsOf(reply).map(windowLine);
  if (op === "apps") return appsOf(reply).map(appLine);
  return [JSON.stringify(value)];
}

/** Of several windows, the focused one, else the newest (X ids grow per app). */
function chosenWindow(matching: readonly WindowInfo[]): WindowInfo | undefined {
  return single(matching) ?? [...matching].sort((a, b) => b.id - a.id)[0];
}

/**
 * The agent-facing documentation, written once per kernel and again when a
 * new request asks to rewrite it.
 */
function documentationChannel(write: Write, requestMeta: () => unknown) {
  let documented = false;
  let documentationRequest: unknown;
  return {
    show(): void {
      if (documented) return;
      write(DOCUMENTATION, "cua.core");
      documented = true;
      documentationRequest = requestMeta();
    },
    rewrite(): void {
      if (!documented) {
        this.show();
        return;
      }
      const meta = requestMeta();
      if (meta == null || meta !== documentationRequest) {
        write(DOCUMENTATION, "cua.core");
        documentationRequest = meta;
      }
    },
  };
}

async function waitForWindow(
  desktop: { windows: () => Promise<WindowInfo[]>; write: Write },
  query: WindowQuery,
  options: { timeoutMs?: number; emit?: boolean },
): Promise<WindowInfo> {
  const timeout = options.timeoutMs ?? 10000;
  const deadline = Date.now() + timeout;
  for (;;) {
    const matching = (await desktop.windows()).filter((window) =>
      windowMatches(window, query),
    );
    const chosen = chosenWindow(matching);
    if (chosen) {
      if (options.emit !== false)
        desktop.write(
          windowLine(chosen) +
            (matching.length > 1
              ? ` (of ${String(matching.length)} matching windows: focused or newest)`
              : ""),
          "cua.state",
        );
      return chosen;
    }
    if (Date.now() >= deadline)
      throw new Error(
        `No window matching ${describe(query)} appeared within ${String(timeout)} ms.`,
      );
    await sleep(250);
  }
}

/** Adapt the public CUA contract to OpenCuria's run-owned native I/O service. */
export function createCua(
  native: Native,
  write: Write,
  emitImage: (value: Uint8Array) => Promise<void>,
  requestMeta: () => unknown = () => undefined,
) {
  const documentation = documentationChannel(write, requestMeta);
  const { windows, resolveWindow } = createWindows(native, write);

  async function inventory(
    op: InventoryOperation,
    options: ObservationOptions = {},
  ): Promise<unknown> {
    documentation.show();
    const reply = await native(op);
    const value = reply["items"] ?? reply;
    if (options.emit !== false)
      write(
        inventoryLines(op, reply, value).join("\n") || "(none)",
        "cua.state",
      );
    return value;
  }

  return {
    getState: (options?: ObservationOptions) => inventory("inventory", options),
    listWindows: (options?: ObservationOptions) =>
      inventory("windows", options),
    listApps: (options?: ObservationOptions) => inventory("apps", options),
    getApp: async (
      target: unknown,
      options: { emit?: boolean | undefined } = {},
    ) => {
      documentation.show();
      return await bindApp(
        { native, write, emitImage, resolveWindow },
        target,
        options,
      );
    },
    waitForWindow: async (
      query: WindowQuery,
      options: { timeoutMs?: number; emit?: boolean } = {},
    ) => {
      documentation.show();
      return await waitForWindow({ windows, write }, query, options);
    },
    computer: {
      target: "linux",
      launch_app: async (input: { app: string }) => {
        await native("launch_app", input);
      },
    },
    // An async method: a failed write rejects the call instead of throwing.
    rewriteDocumentation: () =>
      new Promise<void>((resolve) => {
        documentation.rewrite();
        resolve();
      }),
  };
}
