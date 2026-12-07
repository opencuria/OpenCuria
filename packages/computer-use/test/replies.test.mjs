import { test } from "node:test";
import assert from "node:assert/strict";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/replies.js")} */
const replies = await loadSource(new URL("../src/replies.ts", import.meta.url));

/** @param {() => unknown} read */
function protocolError(read, operation = "state") {
  assert.throws(read, {
    code: "NATIVE_PROTOCOL_ERROR",
    message: `Invalid native response to ${operation}`,
    effectStatus: "unknown",
  });
}

test("reads windows and apps by their id types", () => {
  const windows = [{ id: 1, app: "gedit" }];
  assert.deepEqual(replies.windowsOf({ items: windows }), windows);
  protocolError(() => replies.windowsOf({ items: [{ id: "1" }] }), "windows");
  protocolError(() => replies.windowsOf({}), "windows");
  const apps = [{ id: "gedit.desktop", displayName: "Text Editor" }];
  assert.deepEqual(replies.appsOf({ items: apps }), apps);
  protocolError(() => replies.appsOf({ items: [{ id: 2 }] }), "apps");
});

test("reads a tree and a screenshot from a state reply", () => {
  const reply = {
    source: "atspi",
    nodes: [{ id: 1 }],
    image: "abc",
    region: null,
    width: 1,
  };
  assert.equal(replies.treeOf(reply), reply);
  protocolError(() => replies.treeOf({ nodes: [{ id: "1" }] }));
  protocolError(() => replies.treeOf({}));
  assert.equal(replies.screenshotOf(reply), reply);
  assert.equal(
    replies.screenshotOf({ image: "abc", region: [0, 0, 1, 1] }).image,
    "abc",
  );
  protocolError(() => replies.screenshotOf({ image: "abc" }));
  protocolError(() => replies.screenshotOf({ image: 1, region: null }));
});

test("reads file chooser results and typed characters", () => {
  assert.deepEqual(replies.filesOf({ files: ["/a", "/b"] }, "upload"), [
    "/a",
    "/b",
  ]);
  protocolError(
    () => replies.filesOf({ files: ["/a", 1] }, "upload"),
    "upload",
  );
  assert.equal(replies.dialogOf({ dialog: "Open File" }), "Open File");
  assert.equal(replies.dialogOf({ dialog: 1 }), undefined);
  assert.equal(replies.charactersSentOf({ charactersSent: 12 }), 12);
  protocolError(() => replies.charactersSentOf({}), "type_characters");
});
