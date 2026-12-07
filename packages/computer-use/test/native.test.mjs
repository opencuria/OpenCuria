import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { loadSourceIn, runtimeFolder } from "./testUtils.mjs";

/** @typedef {typeof import("../src/native.js") & typeof import("../src/protocol.js")} Modules */

const CONTEXT = { session_id: "s", turn_id: "t" };

/**
 * A driver client whose linux.py is the fake driver.
 * @param {import("node:test").TestContext} t
 * @param {import("../src/protocol.js").RuntimeContext} [context]
 */
async function client(t, context = CONTEXT) {
  /** @type {Modules} */
  const { NativeClient, CuaError } = await loadSourceIn(
    await runtimeFolder(t),
    new URL("../src/native.ts", import.meta.url),
    new URL("../src/protocol.ts", import.meta.url),
  );
  const native = new NativeClient(context);
  t.after(() => native.close());
  return { native, CuaError };
}

/**
 * Whether an error is the runtime's error with this code, message and effect.
 * @param {Modules["CuaError"]} CuaError
 * @param {string} code
 * @param {RegExp} message
 * @param {string} [effectStatus]
 */
function cuaError(CuaError, code, message, effectStatus) {
  /** @param {unknown} error */
  return (error) =>
    error instanceof CuaError &&
    error.code === code &&
    message.test(error.message) &&
    (effectStatus === undefined || error.effectStatus === effectStatus);
}

test("starts the driver with the session's display and only its own environment", async (t) => {
  const { native } = await client(t, {
    ...CONTEXT,
    display: ":7",
    xauthority: "/run/xauth",
    dbus_session_bus_address: "unix:path=/run/bus",
    generation: 3,
    screenshot_max_dimension: 800,
  });
  assert.deepEqual(await native.request("environment"), {
    PATH: "/usr/bin:/bin",
    DISPLAY: ":7",
    XAUTHORITY: "/run/xauth",
    DBUS_SESSION_BUS_ADDRESS: "unix:path=/run/bus",
    OPENCURIA_CUA_GENERATION: "3",
    OPENCURIA_CUA_MAX_DIMENSION: "800",
  });
});

test("an unset generation and screenshot size use their defaults", async (t) => {
  const { native } = await client(t);
  const environment = await native.request("environment");
  assert.equal(environment["OPENCURIA_CUA_GENERATION"], "0");
  assert.equal(environment["OPENCURIA_CUA_MAX_DIMENSION"], "2400");
});

test("answers each request by its id, whatever order the driver replies in", async (t) => {
  const { native } = await client(t);
  const first = native.request("later", { n: 1 });
  const second = native.request("echo", { n: 2 });
  const [a, b] = await Promise.all([first, second]);
  assert.deepEqual(a["args"], { n: 1 });
  assert.deepEqual(b["args"], { n: 2 });
  assert.equal(a["pid"], b["pid"]);
});

test("a reply line may arrive in pieces; replies to no pending request are skipped", async (t) => {
  const { native } = await client(t);
  assert.deepEqual(await native.request("split"), { split: true });
  assert.equal((await native.request("echo"))["op"], "echo");
});

test("driver errors keep their code and effect, with bounded messages", async (t) => {
  const { native, CuaError } = await client(t);
  await assert.rejects(
    native.request("fail", {
      code: "NO_WINDOW",
      error: "x".repeat(3000),
      effect_status: "none",
    }),
    (error) =>
      cuaError(CuaError, "NO_WINDOW", /^x+$/, "none")(error) &&
      error instanceof Error &&
      error.message.length === 2000,
  );
  await assert.rejects(
    native.request("fail", { error: "lost" }),
    cuaError(CuaError, "NATIVE_ERROR", /^lost$/, "unknown"),
  );
});

/** @type {[string, string][]} */
const INVALID_REPLIES = [
  ["a line that is no JSON", "garbage"],
  ["a reply that is no object", "array"],
  ["a successful reply without an output object", "scalar"],
];
for (const [kind, op] of INVALID_REPLIES)
  test(`${kind} fails the request and the next request starts a new driver`, async (t) => {
    const { native, CuaError } = await client(t);
    const before = (await native.request("echo"))["pid"];
    await assert.rejects(
      native.request(op),
      cuaError(
        CuaError,
        "NATIVE_PROTOCOL_ERROR",
        /^Invalid native response$/,
        "unknown",
      ),
    );
    // Requests while the killed driver exits fail: retry until a new one answers.
    let after = before;
    for (let attempt = 0; attempt < 50 && after === before; attempt++)
      after = (await native.request("echo").catch(() => ({ pid: before })))[
        "pid"
      ];
    assert.notEqual(after, before);
  });

test("an oversized reply is refused", async (t) => {
  const { native, CuaError } = await client(t);
  await assert.rejects(
    native.request("flood"),
    cuaError(CuaError, "OUTPUT_LIMIT", /exceeded its byte limit/, "unknown"),
  );
});

test("a driver that exits fails its requests; the next request restarts it", async (t) => {
  const { native, CuaError } = await client(t);
  await assert.rejects(
    native.request("exit"),
    cuaError(CuaError, "DRIVER_CLOSED", /disconnected/, "unknown"),
  );
  assert.equal((await native.request("echo"))["op"], "echo");
});

test("a request to a driver that died unnoticed fails without ending the runtime", async (t) => {
  const { native, CuaError } = await client(t);
  const pid = Number((await native.request("echo"))["pid"]);
  process.kill(pid, "SIGKILL");
  // Wait until the driver is dead but not yet reaped: its exit is unseen.
  const deadline = Date.now() + 5000;
  while (
    readFileSync(`/proc/${String(pid)}/stat`, "utf8").split(" ")[2] !== "Z"
  )
    assert.ok(Date.now() < deadline, "the driver did not die");
  await assert.rejects(
    native.request("echo"),
    cuaError(CuaError, "DRIVER_CLOSED", /disconnected/, "unknown"),
  );
  // An unhandled write error would end the test process before this point.
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal((await native.request("echo"))["op"], "echo");
});

test("close fails pending requests and refuses later ones", async (t) => {
  const { native, CuaError } = await client(t);
  const pending = native.request("later");
  await native.close();
  await assert.rejects(
    pending,
    cuaError(CuaError, "DRIVER_CLOSED", /was closed|disconnected/, "unknown"),
  );
  await assert.rejects(
    native.request("echo"),
    cuaError(CuaError, "DRIVER_CLOSED", /has ended/),
  );
  await native.close();
});
