import { test } from "node:test";
import assert from "node:assert/strict";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/execution.js") & typeof import("../src/protocol.js")} */
const { Execution, CuaError } = await loadSource(
  new URL("../src/execution.ts", import.meta.url),
  new URL("../src/protocol.ts", import.meta.url),
);

const CONTEXT = { session_id: "s", turn_id: "t" };

function execution() {
  return new Execution(CONTEXT, () => undefined);
}

/** @param {number} bytes */
function image(bytes) {
  return {
    type: /** @type {const} */ ("image"),
    mimeType: "image/png",
    data: Buffer.alloc(bytes).toString("base64"),
  };
}

/** @param {import("@modelcontextprotocol/sdk/types.js").CallToolResult} result */
function texts(result) {
  return result.content.flatMap((block) =>
    block.type === "text" ? [block.text] : [],
  );
}

test("collects text per channel and separates observations by lines", () => {
  const run = execution();
  run.add({ type: "text", text: "a" });
  run.add({ type: "text", text: "b" });
  run.add({ type: "text", text: "state 1" }, "cua.state");
  run.add({ type: "text", text: "state 2" }, "cua.state");
  run.add({ type: "text", text: "x" }, "user");
  run.add({ type: "text", text: "y" }, "user");
  assert.deepEqual(texts(run.result(undefined, performance.now())), [
    "ab",
    "state 1\nstate 2",
    "xy",
  ]);
});

test("stops printing at the text limit", () => {
  const run = execution();
  run.add({ type: "text", text: "x".repeat(70 * 1024) });
  run.add({ type: "text", text: "more" }, "other");
  const [first, ...rest] = texts(run.result(undefined, performance.now()));
  assert.equal(first?.length, 64 * 1024);
  assert.deepEqual(rest, []);
});

test("keeps two images within 4 MiB and notes once that others were left out", () => {
  const run = execution();
  run.add(image(10));
  run.add(image(10));
  run.add(image(10));
  run.add(image(10));
  const result = run.result(undefined, performance.now());
  assert.equal(
    result.content.filter((block) => block.type === "image").length,
    2,
  );
  assert.equal(
    texts(result).filter((text) => text.startsWith("[Image omitted")).length,
    1,
  );
  const big = execution();
  big.add(image(5 * 1024 * 1024));
  assert.equal(big.content.filter((block) => block.type === "image").length, 0);
});

test("returns an empty text for a silent run and times it", () => {
  const result = execution().result(undefined, performance.now() - 5);
  assert.deepEqual(result.content, [{ type: "text", text: "" }]);
  assert.equal(result.isError, false);
  const duration = result._meta?.["codex/nodeReplExecutionDurationMs"];
  assert.ok(typeof duration === "number" && duration >= 5);
});

test("keeps printed output for code errors and timeouts only", () => {
  const run = execution();
  run.add({ type: "text", text: "printed" });
  assert.deepEqual(texts(run.result(new CuaError("TIMEOUT", "Timed out"), 0)), [
    "printed",
    "Timed out",
  ]);
  assert.deepEqual(
    texts(run.result(new CuaError("NO_WINDOW", "No window"), 0)),
    ["No window"],
  );
  assert.deepEqual(texts(run.result(new Error("boom"), 0)), ["boom"]);
});

test("refuses a result above 6 MiB", () => {
  const run = execution();
  for (let index = 0; index < 4; index += 1)
    run.content.push(image(2 * 1024 * 1024));
  const result = run.result(undefined, 0);
  assert.equal(result.isError, true);
  assert.deepEqual(result._meta?.["computer_use"], {
    code: "OUTPUT_LIMIT",
    effect_status: "possible",
  });
});
