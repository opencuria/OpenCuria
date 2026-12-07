import { test } from "node:test";
import assert from "node:assert/strict";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/windowMatching.js")} */
const windows = await loadSource(
  new URL("../src/windowMatching.ts", import.meta.url),
);

const EDITOR = { id: 1, app: "gedit", title: "notes.txt", focused: true };
const DIALOG = {
  id: 2,
  app: "gedit",
  title: "Save As",
  modal: true,
  window_type: "dialog",
  transient_for: 1,
};
const MENU = { id: 3, app: "gedit", title: "", window_type: "popup_menu" };
const BROWSER = { id: 4, app: "firefox", title: "Docs" };

test("queries match app and title text or window fields", () => {
  assert.equal(windows.windowMatches(EDITOR, "gedit"), true);
  assert.equal(windows.windowMatches(EDITOR, /NOTES/i), true);
  assert.equal(windows.windowMatches(EDITOR, { windowId: 1 }), true);
  assert.equal(windows.windowMatches(EDITOR, { windowId: 2 }), false);
  assert.equal(
    windows.windowMatches(DIALOG, {
      app: "ged",
      title: "save",
      type: "dialog",
      modal: true,
    }),
    true,
  );
  assert.equal(windows.windowMatches(EDITOR, { modal: true }), false);
  assert.equal(windows.windowMatches(MENU, { title: "" }), true);
});

test("an app's popup menus are not the window meant", () => {
  assert.deepEqual(windows.matchingWindows([EDITOR, MENU, BROWSER], "gedit"), [
    EDITOR,
  ]);
  assert.deepEqual(windows.matchingWindows([MENU], "gedit"), [MENU]);
  const menus = [MENU, { ...MENU, id: 5, window_type: "tooltip" }];
  assert.deepEqual(windows.matchingWindows(menus, "gedit"), menus);
});

test("picks the only window or the only focused one", () => {
  assert.equal(windows.single([BROWSER]), BROWSER);
  assert.equal(windows.single([EDITOR, DIALOG]), EDITOR);
  assert.equal(windows.single([DIALOG, BROWSER]), undefined);
  assert.equal(windows.single([]), undefined);
});

test("reads the window id a getApp target names", () => {
  assert.deepEqual(windows.windowIdOf({ windowId: 7 }), { windowId: 7 });
  assert.deepEqual(windows.windowIdOf({ windowId: undefined }), {
    windowId: undefined,
  });
  assert.equal(windows.windowIdOf({ app: "gedit" }), undefined);
  assert.equal(windows.windowIdOf("gedit"), undefined);
  assert.equal(windows.windowIdOf(null), undefined);
  const pattern = Object.assign(/x/, { windowId: 1 });
  assert.equal(windows.windowIdOf(pattern), undefined);
});

test("describes windows and apps in one line", () => {
  assert.equal(windows.windowLine(EDITOR), "1 gedit “notes.txt” (focused)");
  assert.equal(windows.windowLine(DIALOG), "2 gedit “Save As” (dialog, modal)");
  assert.equal(
    windows.windowLine({ id: 6, app: "xterm", window_type: "normal" }),
    "6 xterm",
  );
  assert.equal(
    windows.appLine({
      id: "org.gnome.gedit.desktop",
      displayName: "Text Editor",
      windows: [EDITOR, DIALOG],
    }),
    "Text Editor (org.gnome.gedit) — open: 1, 2",
  );
  assert.equal(
    windows.appLine({ id: "firefox", displayName: "Firefox" }),
    "Firefox (firefox)",
  );
});
