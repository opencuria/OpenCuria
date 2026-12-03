/** The agent-facing handle of one bound app window. */

import {
  AppSession,
  nodeLine,
  type AppContext,
  type Located,
  type ScreenshotOptions,
} from "./appSession.js";
import type { NativeReply } from "./protocol.js";
import { charactersSentOf, dialogOf, filesOf } from "./replies.js";
import {
  describe,
  element,
  isQuery,
  type Node,
  type ObservationOptions,
  type Query,
  type Target,
  type Tree,
} from "./tree.js";

interface Timeout {
  timeoutMs?: number;
}

const QUERY_SHAPE =
  "a string, RegExp or { role, name, text, value, states, within }";

function checkDuration(durationMs: number | undefined): void {
  if (
    durationMs !== undefined &&
    (!Number.isSafeInteger(durationMs) || durationMs < 0)
  )
    throw new Error("durationMs must be a non-negative safe integer.");
}

function findReport(
  query: Query,
  tree: Tree,
  matches: readonly Node[],
  limit: number | undefined,
): string {
  if (!matches.length)
    return `No element matches ${describe(query)}${tree.truncated ? " (the tree was partial)" : ""}`;
  const shown = Math.max(1, limit ?? 30);
  const more =
    matches.length > shown
      ? [
          `… ${String(matches.length - shown)} more (pass { limit } or a narrower query)`,
        ]
      : [];
  return [...matches.slice(0, shown).map(nodeLine), ...more].join("\n");
}

function observationMethods(session: AppSession) {
  return {
    getAXState: async (options: ObservationOptions = {}) =>
      session.emitState(
        describe(options.root ?? null),
        await session.readTree(options),
        options,
      ),
    getScreenshot: async (options: ScreenshotOptions = {}) =>
      await session.screenshot(options),
    getAXStateAndScreenshot: async (
      options: ScreenshotOptions & ObservationOptions = {},
    ) => await session.stateAndScreenshot(options),
    find: async (
      query: Query,
      options: { emit?: boolean; limit?: number } = {},
    ) => {
      if (!isQuery(query)) throw new Error(`find expects ${QUERY_SHAPE}.`);
      const { tree, matches } = await session.candidates(query);
      if (options.emit !== false)
        session.write(findReport(query, tree, matches, options.limit));
      return matches.map(element);
    },
    waitFor: async (
      query: Query,
      options: Timeout & { gone?: boolean; emit?: boolean } = {},
    ) => {
      if (!isQuery(query)) throw new Error(`waitFor expects ${QUERY_SHAPE}.`);
      const timeout = options.timeoutMs ?? 10000;
      if (!Number.isFinite(timeout) || timeout < 0)
        throw new Error("timeoutMs must be a non-negative number.");
      return await session.waitFor(query, {
        timeout,
        gone: options.gone === true,
        emit: options.emit !== false,
      });
    },
  };
}

/** Throw unless an action located an element (not coordinates). */
function elementOnly(located: Located, message: string): { elementId: number } {
  if ("coordinates" in located) throw new Error(message);
  return located;
}

function pointerMethods(session: AppSession) {
  return {
    click: async (
      target: Target,
      options: Timeout & {
        mouseButton?: string;
        clickCount?: number;
        durationMs?: number;
        key?: string;
      } = {},
    ) => {
      const { timeoutMs, ...click } = options;
      checkDuration(click.durationMs);
      await session.act(target, timeoutMs, (located) =>
        session.call("click", { ...session.base(), ...located, ...click }),
      );
    },
    hover: async (target: Target, options: Timeout = {}) => {
      await session.act(target, options.timeoutMs, (located) =>
        session.call("hover", { ...session.base(), ...located }),
      );
    },
    focus: async (target: Target, options: Timeout = {}) => {
      await session.act(target, options.timeoutMs, async (located) => {
        const op = "coordinates" in located ? "click" : "focus";
        await session.call(op, { ...session.base(), ...located });
      });
    },
    drag: async (from: Target, to: Target, options: Timeout = {}) => {
      const start = await session.locate(from, options.timeoutMs);
      const end = await session.locate(to, options.timeoutMs);
      await session.call("drag", {
        ...session.base(),
        ...("coordinates" in start
          ? { from: start.coordinates }
          : { fromElementId: start.elementId }),
        ...("coordinates" in end
          ? { to: end.coordinates }
          : { toElementId: end.elementId }),
      });
    },
    scroll: async (
      target: Target,
      direction: string,
      distance?: number | { pixels: number },
    ) => {
      if (typeof distance === "number")
        throw new Error("Linux scroll accepts { pixels }, not pages.");
      if (
        distance &&
        (!Number.isFinite(distance.pixels) || distance.pixels <= 0)
      )
        throw new Error("pixels must be a positive finite number.");
      await session.act(target, undefined, (located) =>
        session.call("scroll", {
          ...session.base(),
          ...located,
          direction,
          ...(distance ? { pixels: distance.pixels } : {}),
        }),
      );
    },
    scrollIntoView: async (target: Target, options: Timeout = {}) => {
      await session.act(target, options.timeoutMs, async (located) => {
        const found = elementOnly(located, "scrollIntoView needs an element.");
        await session.call("scroll_into_view", { ...session.base(), ...found });
      });
    },
  };
}

function editMethods(session: AppSession) {
  return {
    selectText: async (
      target: Target,
      text: string,
      options: {
        prefix?: string;
        suffix?: string;
        selectionType?: string;
      } = {},
    ) => {
      await session.act(target, undefined, async (located) => {
        const found = elementOnly(located, "selectText needs an element.");
        await session.call("select_text", {
          ...session.base(),
          ...found,
          text,
          ...options,
        });
      });
    },
    setValue: async (
      target: Target,
      value: string | number | boolean,
      options: Timeout = {},
    ): Promise<NativeReply> =>
      await session.act(
        target,
        options.timeoutMs,
        async (located) => {
          const found = elementOnly(
            located,
            "setValue needs an element (ID or query), not coordinates.",
          );
          return await session.call("set_value", {
            ...session.base(),
            ...found,
            value,
          });
        },
        "edit",
      ),
    paste: async (text: string, options?: { format?: string }) => {
      if (options?.format !== undefined && options.format !== "text")
        throw new Error("Linux paste supports only text format.");
      await session.call("type_text", { ...session.base(), text });
    },
  };
}

function typingMethods(session: AppSession) {
  return {
    pressKey: async (
      key: string,
      options: { durationMs?: number; repeat?: number } = {},
    ) => {
      checkDuration(options.durationMs);
      await session.call("press_key", { ...session.base(), key, ...options });
    },
    typeCharacters: async (text: string) => {
      const reply = await session.call("type_characters", {
        ...session.base(),
        text,
      });
      return { charactersSent: charactersSentOf(reply) };
    },
    typeText: async (
      text: string,
      target?: Target | null,
      options: Timeout = {},
    ) => {
      if (target === undefined || target === null) {
        await session.call("type_text", { ...session.base(), text });
        return;
      }
      await session.act(
        target,
        options.timeoutMs,
        async (located) => {
          if ("coordinates" in located) {
            await session.call("click", { ...session.base(), ...located });
            await session.call("type_text", { ...session.base(), text });
          } else {
            await session.call("type_text", {
              ...session.base(),
              text,
              ...located,
            });
          }
        },
        "edit",
      );
    },
    performSecondaryAction: async (target: Target, action: string) => {
      await session.act(target, undefined, async (located) => {
        const found = elementOnly(
          located,
          "performSecondaryAction needs an element.",
        );
        await session.call("secondary", {
          ...session.base(),
          ...found,
          action,
        });
      });
    },
  };
}

function triggerArgs(located: Located): Record<string, unknown> {
  return "coordinates" in located
    ? { triggerCoordinates: located.coordinates }
    : { triggerElementId: located.elementId };
}

function elementMethods(session: AppSession) {
  return {
    getBounds: async (target: Target) =>
      await session.call("bounds", {
        ...session.base(),
        elementId: await session.elementId(target),
      }),
    chooseFiles: async (
      paths: string | string[],
      options: Timeout & { trigger?: Target } = {},
    ) => {
      const trigger =
        options.trigger === undefined
          ? {}
          : triggerArgs(await session.locate(options.trigger));
      const reply = await session.call("choose_files", {
        ...session.base(),
        paths,
        timeoutMs: options.timeoutMs,
        ...trigger,
      });
      const files = filesOf(reply, "choose_files");
      const dialog = dialogOf(reply);
      session.write(
        `Chose ${String(files.length)} file(s)${dialog ? ` in “${dialog}”` : ""}.`,
      );
      return { files, dialog };
    },
    dropFiles: async (
      paths: string | string[],
      target: Target,
      options: Timeout = {},
    ) => {
      const located = await session.locate(target, options.timeoutMs);
      const reply = await session.call("drop_files", {
        ...session.base(),
        paths,
        ...located,
      });
      const files = filesOf(reply, "drop_files");
      session.write(`Dropped ${String(files.length)} file(s).`);
      return { files };
    },
    activate: async () => {
      await session.call("activate", session.base());
    },
  };
}

/** Bind the window that `target` names and return its agent-facing app handle. */
export async function bindApp(
  context: AppContext,
  target: unknown,
  options: { emit?: boolean | undefined } = {},
) {
  const session = await AppSession.bind(context, target);
  const app = {
    windowId: session.window.id,
    window: session.window,
    ...observationMethods(session),
    ...pointerMethods(session),
    ...editMethods(session),
    ...typingMethods(session),
    ...elementMethods(session),
  };
  session.onRebound = (window) => {
    app.windowId = window.id;
    app.window = window;
  };
  const initial = await session.readTree();
  session.emitState("null", initial, { emit: options.emit });
  return app;
}
