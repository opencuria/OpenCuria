import { test } from "vitest";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/protocol.js")} */
const protocol = await loadSource(
  new URL("../src/protocol.ts", import.meta.url),
);

/**
 * A JSON file of the repository, relative to this package.
 * @param {string} file
 * @returns {Promise<unknown>}
 */
async function json(file) {
  return JSON.parse(await readFile(new URL(file, import.meta.url), "utf8"));
}

test("the runner ships this version's runtime, built from these sources", async () => {
  // `npm test` builds dist/ first; installed runtimes reject changed bytes,
  // so a source change ships under a new version (README).
  const built = await json("../dist/manifest.json");
  const shipped = await json(
    `../../../runner/src/runtime/assets/computer-use-${protocol.VERSION}.json`,
  );
  assert.deepEqual(
    Reflect.get(Object(shipped), "manifest"),
    built,
    "Bump the version, run build.mjs and pack.py, and delete the old asset",
  );
  assert.equal(Reflect.get(Object(built), "version"), protocol.VERSION);
});

test("tells JSON objects and run contexts apart", () => {
  assert.equal(protocol.isRecord({}), true);
  assert.equal(protocol.isRecord([]), false);
  assert.equal(protocol.isRecord(null), false);
  assert.equal(
    protocol.isRuntimeContext({ session_id: "s", turn_id: "t" }),
    true,
  );
  assert.equal(
    protocol.isRuntimeContext({ session_id: "s", turn_id: 1 }),
    false,
  );
  assert.equal(protocol.isRuntimeContext("s"), false);
});

test("turns a CuaError into a coded tool error with its effect", () => {
  const result = protocol.errorResult(
    new protocol.CuaError("NO_WINDOW", "No window", "none"),
  );
  assert.equal(result.isError, true);
  assert.deepEqual(result.content, [{ type: "text", text: "No window" }]);
  assert.deepEqual(result._meta?.["computer_use"], {
    code: "NO_WINDOW",
    effect_status: "none",
  });
  assert.equal(new protocol.CuaError("X", "y").effectStatus, "none");
});

test("reports other failures with an unknown effect and a bounded message", () => {
  const plain = protocol.errorResult(new Error("x".repeat(5000)));
  assert.deepEqual(plain._meta?.["computer_use"], {
    code: "COMPUTER_USE_ERROR",
    effect_status: "unknown",
  });
  const [block] = plain.content;
  assert.equal(block?.type === "text" ? block.text.length : 0, 4000);
  const thrown = protocol.errorResult("not an error");
  const [message] = thrown.content;
  assert.equal(
    message?.type === "text" ? message.text : "",
    "Computer use failed",
  );
});

test("publishes the versioned contract and its limits", () => {
  assert.match(protocol.VERSION, /^\d+\.\d+\.\d+$/);
  assert.ok(protocol.TOOLS.length > 0);
  assert.equal(typeof protocol.DOCUMENTATION, "string");
  assert.ok(protocol.MAX_RESULT_BYTES > protocol.MAX_IMAGE_BYTES);
});
