import { test } from "node:test";
import assert from "node:assert/strict";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/windows.js")} */
const { createWindows } = await loadSource(
  new URL("../src/windows.ts", import.meta.url),
);

/** @typedef {import("../src/windowMatching.js").WindowInfo} WindowInfo */

const EDITOR = { id: 1, app: "gedit", title: "notes.txt" };
const SECOND = { id: 2, app: "gedit", title: "todo.txt" };
const BROWSER = { id: 3, app: "firefox", title: "Docs" };

/** @param {WindowInfo[]} open */
function desktop(open) {
  /** @type {string[]} */
  const calls = [];
  /** @type {import("../src/protocol.js").Native} */
  const native = (op) => {
    calls.push(op);
    if (op === "windows") return Promise.resolve({ items: open });
    if (op === "apps") return Promise.resolve({ items: [] });
    return Promise.reject(new Error(`unexpected ${op}`));
  };
  return { calls, ...createWindows(native, () => undefined) };
}

test("lists the driver's windows", async () => {
  assert.deepEqual(await desktop([EDITOR]).windows(), [EDITOR]);
});

test("binds a window id from listWindows", async () => {
  const { resolveWindow } = desktop([EDITOR, BROWSER]);
  assert.equal(await resolveWindow({ windowId: 3 }), BROWSER);
  await assert.rejects(
    resolveWindow({ windowId: 9 }),
    /Window 9 is unavailable/,
  );
  await assert.rejects(
    resolveWindow({ windowId: 0 }),
    /getApp requires \{ windowId \}/,
  );
  await assert.rejects(
    resolveWindow({ windowId: "3" }),
    /getApp requires \{ windowId \}/,
  );
});

test("finds the one window a query means and refuses ambiguous ones", async () => {
  const { resolveWindow } = desktop([EDITOR, SECOND, BROWSER]);
  assert.equal(await resolveWindow("firefox", 0, false), BROWSER);
  assert.equal(
    await resolveWindow({ app: "gedit", title: "todo" }, 0, false),
    SECOND,
  );
  await assert.rejects(
    resolveWindow("gedit", 0, false),
    (error) =>
      error instanceof Error &&
      error.message.startsWith(
        'Several windows match "gedit"; pass { windowId } or a title:',
      ) &&
      error.message.includes("1 gedit “notes.txt”"),
  );
  await assert.rejects(
    resolveWindow(42, 0, false),
    /getApp requires an app name/,
  );
});

test("lists the open windows when none matches, after waiting for the timeout", async () => {
  const { resolveWindow, calls } = desktop([EDITOR]);
  await assert.rejects(
    resolveWindow("calculator", 0, false),
    /No open window matches "calculator"\. Open windows:\n1 gedit/,
  );
  const started = Date.now();
  await assert.rejects(
    resolveWindow(/calc/, 300, true),
    /No open window matches \/calc\//,
  );
  assert.ok(Date.now() - started >= 300);
  assert.ok(calls.filter((op) => op === "windows").length >= 3);
  assert.equal(calls.includes("apps"), false);
  await assert.rejects(
    desktop([]).resolveWindow("calc", 0, true),
    /Open windows:\n\(none\)/,
  );
});
