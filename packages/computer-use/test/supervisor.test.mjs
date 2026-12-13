import { onTestFinished, test } from "vitest";
import assert from "node:assert/strict";
import { writeFile } from "node:fs/promises";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import {
  driverRequests,
  loadSourceIn,
  output as text,
  runtimeFolder,
} from "./testUtils.mjs";

/** @typedef {import("@modelcontextprotocol/sdk/types.js").CallToolResult} CallToolResult */

const CONTEXT = { session_id: "session", turn_id: "turn" };
const WAIT = "await new Promise((resolve) => setTimeout(resolve, 5000));";

/**
 * A supervisor in a runtime folder with the built worker and the fake driver.
 */
async function supervisor() {
  const folder = await runtimeFolder();
  /** @type {typeof import("../src/supervisor.js")} */
  const { createSupervisor } = await loadSourceIn(
    folder,
    new URL("../src/supervisor.ts", import.meta.url),
  );
  const runtime = createSupervisor();
  onTestFinished(() => runtime.end());
  /**
   * Run code in a context of the test session.
   * @param {string} code
   * @param {{ context?: Partial<import("../src/protocol.js").RuntimeContext>; timeout?: number; signal?: AbortSignal }} [options]
   */
  const run = (code, { context = {}, timeout, signal } = {}) =>
    runtime.execute(
      timeout === undefined ? { code } : { code, timeout_ms: timeout },
      { ...CONTEXT, ...context },
      signal,
    );
  return { folder, runtime, run };
}

/**
 * The runtime error code and effect status of a result.
 * @param {CallToolResult} result
 */
function failure(result) {
  const meta = result._meta?.["computer_use"];
  if (typeof meta !== "object" || meta === null) return undefined;
  return {
    code: Reflect.get(meta, "code"),
    effect: Reflect.get(meta, "effect_status"),
  };
}

/**
 * Whether a call is still running after a moment.
 * @param {Promise<unknown>} call
 */
async function stillRunning(call) {
  return await Promise.race([
    call.then(() => false),
    sleep(200).then(() => true),
  ]);
}

test("refuses empty, oversized or non-string code and invalid timeouts", async () => {
  const { runtime } = await supervisor();
  /** @type {[Record<string, unknown>, RegExp][]} */
  const invalid = [
    [{ code: "" }, /non-empty JavaScript source/],
    [{ code: " \n" }, /non-empty JavaScript source/],
    [{ code: 42 }, /non-empty JavaScript source/],
    [{ code: `//${"x".repeat(64 * 1024 - 1)}` }, /exceeds 64 KiB/],
    [{ code: "1", timeout_ms: 0 }, /timeout_ms must be/],
    [{ code: "1", timeout_ms: 1.5 }, /timeout_ms must be/],
    [{ code: "1", timeout_ms: "100" }, /timeout_ms must be/],
    [{ code: "1", timeout_ms: 2_147_483_648 }, /timeout_ms must be/],
  ];
  for (const [args, message] of invalid) {
    const result = await runtime.execute(args, CONTEXT);
    assert.deepEqual(failure(result), {
      code: "INVALID_ARGUMENT",
      effect: "none",
    });
    assert.match(text(result), message);
  }
  const limits = await runtime.execute(
    { code: `//${"x".repeat(64 * 1024 - 2)}`, timeout_ms: 2_147_483_647 },
    CONTEXT,
  );
  assert.equal(limits.isError, false);
});

test("a run needs a session and turn identity and keeps its first session", async () => {
  const { runtime, run } = await supervisor();
  const anonymous = await runtime.execute(
    { code: "1" },
    { session_id: "session", turn_id: "" },
  );
  assert.equal(failure(anonymous)?.code, "INVALID_CONTEXT");
  runtime.bindContext(CONTEXT);
  assert.throws(() => {
    runtime.bindContext({ session_id: "other", turn_id: "turn" });
  }, /cannot change its owning session/);
  const other = await run("1", { context: { session_id: "other" } });
  assert.equal(failure(other)?.code, "INVALID_CONTEXT");
  const next = await run("nodeRepl.write('next')", {
    context: { turn_id: "turn-2" },
  });
  assert.equal(text(next), "next");
});

test("the worker runs with only PATH and HOME and a 256 MB heap", async () => {
  const { run } = await supervisor();
  const result = await run(
    "nodeRepl.write(JSON.stringify({ env: process.env, flags: process.execArgv }))",
  );
  assert.deepEqual(JSON.parse(text(result)), {
    env: { PATH: "/usr/bin:/bin", HOME: process.env["HOME"] },
    flags: ["--max-old-space-size=256"],
  });
});

test("keeps state between calls and passes what the worker prints itself", async () => {
  const { run } = await supervisor();
  const first = await run(
    "var kept = 41; process.stdout.write('raw'); await new Promise((resolve) => setTimeout(resolve, 100));",
  );
  assert.equal(text(first), "raw");
  assert.equal(text(await run("nodeRepl.write(kept + 1)")), "42");
});

test("an exception keeps the state and the output; a timeout resets the state", async () => {
  const { run } = await supervisor();
  const thrown = await run(
    "var kept = 1; nodeRepl.write('before'); throw new Error('boom');",
  );
  assert.deepEqual(failure(thrown), {
    code: "JAVASCRIPT_ERROR",
    effect: "possible",
  });
  assert.equal(text(thrown), "before\nboom");
  assert.equal(text(await run("nodeRepl.write(kept)")), "1");
  const loop = await run("while (true) {}", { timeout: 100 });
  // The worker's report and the supervisor's timer race: both end alike.
  assert.deepEqual(failure(loop), { code: "TIMEOUT", effect: "unknown" });
  assert.match(text(loop), /JavaScript timed out; state was reset/);
  assert.equal(text(await run("nodeRepl.write(typeof kept)")), "undefined");
});

test("an error whose message speaks of a timeout or termination keeps the state", async () => {
  const { run } = await supervisor();
  for (const message of [
    "JavaScript execution timed out",
    "execution was terminated",
  ]) {
    const thrown = await run(
      `var kept = 1; throw new Error(${JSON.stringify(message)});`,
    );
    assert.deepEqual(failure(thrown), {
      code: "JAVASCRIPT_ERROR",
      effect: "possible",
    });
    assert.equal(text(thrown), message);
    assert.equal(text(await run("nodeRepl.write(kept)")), "1");
  }
});

test("a promise the code leaves rejected is reported and keeps the state", async () => {
  const { run } = await supervisor();
  const left = await run(
    "var kept = 1; Promise.reject(new Error('boom')); await new Promise((resolve) => setTimeout(resolve, 50));",
  );
  assert.equal(failure(left), undefined);
  assert.match(text(left), /^Uncaught \(in promise\) Error: boom$/m);
  assert.equal(text(await run("nodeRepl.write(kept)")), "1");
});

test("an abort cancels the running call and resets the state; an aborted call never runs", async () => {
  const { run } = await supervisor();
  const controller = new AbortController();
  const running = run(`var kept = 1; ${WAIT}`, { signal: controller.signal });
  await sleep(100);
  controller.abort();
  assert.deepEqual(failure(await running), {
    code: "CANCELLED",
    effect: "unknown",
  });
  assert.equal(text(await run("nodeRepl.write(typeof kept)")), "undefined");
  const aborted = await run("nodeRepl.write('ran')", {
    signal: AbortSignal.abort(),
  });
  assert.equal(failure(aborted)?.code, "CANCELLED");
  assert.doesNotMatch(text(aborted), /ran/);
});

test("a call while another runs is busy, also when both arrive at once", async () => {
  const { run } = await supervisor();
  const first = run(
    "await new Promise((resolve) => setTimeout(resolve, 300)); nodeRepl.write('first');",
  );
  const second = run("nodeRepl.write('second')");
  assert.equal(failure(await second)?.code, "BUSY");
  assert.equal(text(await first), "first");
  const third = run(
    "await new Promise((resolve) => setTimeout(resolve, 300)); nodeRepl.write('third');",
  );
  await sleep(100);
  assert.equal(failure(await run("1"))?.code, "BUSY");
  assert.equal(text(await third), "third");
});

test("a worker that exits resets the state and the next call starts a new one", async () => {
  const { run } = await supervisor();
  await run("var kept = 1;");
  const crashed = await run("process.exit(7)");
  assert.deepEqual(failure(crashed), {
    code: "WORKER_CLOSED",
    effect: "unknown",
  });
  assert.match(text(crashed), /JavaScript state was reset/);
  assert.equal(text(await run("nodeRepl.write(typeof kept)")), "undefined");
});

test("driver operations of a call run between one begin and one end", async () => {
  const { folder, run } = await supervisor();
  assert.equal(text(await run("nodeRepl.write('no driver')")), "no driver");
  assert.deepEqual(await driverRequests(folder), []);
  const result = await run(
    "await cua.computer.launch_app({ app: 'first' }); await cua.computer.launch_app({ app: 'second' }); nodeRepl.write('ok');",
  );
  assert.equal(text(result), "ok");
  const requests = await driverRequests(folder);
  assert.deepEqual(
    requests.map(({ op, args }) => (op === "launch_app" ? args["app"] : op)),
    ["begin", "first", "second", "end"],
  );
  assert.equal(typeof requests[0]?.args["executionId"], "string");
  // A later call without driver operations leaves the driver alone.
  await run("nodeRepl.write('again')");
  assert.equal((await driverRequests(folder)).length, 4);
});

test("a failed driver operation reaches the code; an unconfirmed end fails the call", async () => {
  const { folder, run } = await supervisor();
  const caught = await run(
    "try { await cua.computer.launch_app({ app: 'fail', error: 'no such app' }); } catch (error) { nodeRepl.write(error.message); }",
  );
  assert.equal(caught.isError, false);
  assert.equal(text(caught), "no such app");
  await writeFile(path.join(folder, "fail-end"), "");
  const unconfirmed = await run(
    "await cua.computer.launch_app({ app: 'x' }); nodeRepl.write('done');",
  );
  assert.deepEqual(failure(unconfirmed), {
    code: "CLEANUP_UNCONFIRMED",
    effect: "unknown",
  });
  assert.match(text(unconfirmed), /Could not confirm desktop input cleanup/);
});

test("a restarted desktop restarts only the driver and says so once", async () => {
  const { run } = await supervisor();
  const code =
    "var kept = 'here'; const state = await cua.getState({ emit: false }); nodeRepl.write(`pid=${state.pid} ${kept}`);";
  /** @param {CallToolResult} result */
  const pid = (result) => /pid=(\d+) here$/.exec(text(result))?.[1];
  const first = await run(code, { context: { generation: 1, epoch: "a" } });
  const same = await run(code, { context: { generation: 1, epoch: "a" } });
  assert.ok(pid(first));
  assert.equal(pid(same), pid(first));
  assert.doesNotMatch(text(same), /desktop restarted/);
  const restarted = await run("nodeRepl.write(kept)", {
    context: { generation: 2, epoch: "a" },
  });
  assert.match(text(restarted), /desktop restarted[\s\S]*here$/);
  const newEpoch = await run(code, { context: { generation: 2, epoch: "b" } });
  assert.match(text(newEpoch), /desktop restarted/);
  assert.notEqual(pid(newEpoch), pid(first));
});

test("Stop ends only the running call of its own turn and fences that turn", async () => {
  const { runtime, run } = await supervisor();
  const running = run(WAIT, { context: { turn_id: "t1" } });
  await sleep(100);
  await runtime.endTurn("t2", "Stop");
  assert.equal(await stillRunning(running), true);
  await runtime.endTurn("t1", "Stop");
  assert.deepEqual(failure(await running), {
    code: "CANCELLED",
    effect: "unknown",
  });
  for (const turn of ["t1", "t2"]) {
    const late = await run("1", { context: { turn_id: turn } });
    assert.equal(failure(late)?.code, "TURN_ENDED");
    assert.match(text(late), /cannot resume an ended turn/);
  }
});

test("other turn endings cancel whatever runs and leave the turn open", async () => {
  const { runtime, run } = await supervisor();
  const running = run(WAIT, { context: { turn_id: "t3" } });
  await sleep(100);
  await runtime.endTurn("another", "Interrupt");
  assert.equal(failure(await running)?.code, "CANCELLED");
  const again = await run("nodeRepl.write('again')", {
    context: { turn_id: "t3" },
  });
  assert.equal(text(again), "again");
});

test("only the last 256 stopped turns stay fenced", async () => {
  const { runtime, run } = await supervisor();
  for (let index = 0; index <= 256; index++)
    await runtime.endTurn(`old-${String(index)}`, "Stop");
  const oldest = await run("nodeRepl.write('back')", {
    context: { turn_id: "old-0" },
  });
  assert.equal(text(oldest), "back");
  for (const turn of ["old-1", "old-256"])
    assert.equal(
      failure(await run("1", { context: { turn_id: turn } }))?.code,
      "TURN_ENDED",
    );
});

test("reset cancels the running call and clears the state; end refuses later calls", async () => {
  const { runtime, run } = await supervisor();
  await run("var kept = 1;");
  const running = run(WAIT);
  await sleep(100);
  await runtime.reset();
  assert.equal(failure(await running)?.code, "CANCELLED");
  assert.equal(text(await run("nodeRepl.write(typeof kept)")), "undefined");
  await runtime.end();
  const ended = await run("1");
  assert.equal(failure(ended)?.code, "TURN_ENDED");
  assert.match(text(ended), /runtime has ended/);
});

test("a driver operation still running when the code returns restarts the worker and the driver", async () => {
  const { run } = await supervisor();
  const pid = async () =>
    text(
      await run(
        "nodeRepl.write(String((await cua.getState({ emit: false })).pid), 'pid');",
      ),
    )
      .split("\n")
      .at(-1);
  const before = await pid();
  const result = await run(
    "var kept = 1; void cua.computer.launch_app({ app: 'slow' });",
  );
  assert.equal(failure(result)?.code, "JAVASCRIPT_ERROR");
  assert.match(text(result), /Await every CUA operation/);
  assert.equal(text(await run("nodeRepl.write(typeof kept)")), "undefined");
  assert.notEqual(await pid(), before);
});
