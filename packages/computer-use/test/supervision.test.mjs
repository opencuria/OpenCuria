import { onTestFinished, test } from "vitest";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { setTimeout as sleep } from "node:timers/promises";
import { loadSource, output } from "./testUtils.mjs";

/** @type {typeof import("../src/supervision.js")} */
const { Supervisor } = await loadSource(
  new URL("../src/supervision.ts", import.meta.url),
);

/** @typedef {import("../src/protocol.js").SupervisorMessage} SupervisorMessage */
/** @typedef {import("../src/protocol.js").WorkerRequest} WorkerRequest */
/** @typedef {import("../src/protocol.js").WorkerEvent} WorkerEvent */
/** @typedef {import("../src/protocol.js").RuntimeContext} RuntimeContext */
/** @typedef {import("@modelcontextprotocol/sdk/types.js").CallToolResult} CallToolResult */
/** @typedef {(call: WorkerRequest, worker: FakeWorker) => void | Promise<void>} Behaviour what the worker does with a call */

const SESSION = { session_id: "s-1", turn_id: "t-1" };

/** A promise the test settles later. */
function gate() {
  /** @type {(value?: unknown) => void} */
  let open = () => undefined;
  /** @type {(error: Error) => void} */
  let fail = () => undefined;
  /** @type {Promise<unknown>} */
  const promise = new Promise((resolve, reject) => {
    open = resolve;
    fail = reject;
  });
  // A request may never wait for it: failing it then is no unhandled rejection.
  promise.catch(() => undefined);
  return { promise, open, fail };
}

/** A forked worker double: the test plays the worker's side of the IPC. */
class FakeWorker extends EventEmitter {
  connected = true;
  /** @type {number | null} */
  exitCode = null;
  /** @type {NodeJS.Signals | null} */
  signalCode = null;
  stdout = new EventEmitter();
  stderr = new EventEmitter();
  /** @type {SupervisorMessage[]} */
  sent = [];
  kills = 0;

  /** @param {Behaviour} behaviour */
  constructor(behaviour) {
    super();
    this.behaviour = behaviour;
  }

  /** @param {SupervisorMessage} message */
  send(message) {
    this.sent.push(message);
    if (message.type === "execute")
      setImmediate(() => this.behaviour(message, this));
    return true;
  }

  /** @param {NodeJS.Signals} signal */
  kill(signal) {
    this.kills += 1;
    this.signalCode = signal;
    this.connected = false;
    setImmediate(() => this.emit("exit"));
    return true;
  }

  /** The process ends by itself. @param {number} code */
  crash(code) {
    this.exitCode = code;
    this.connected = false;
    this.emit("exit");
  }

  /** @param {WorkerEvent} event */
  say(event) {
    this.emit("message", event);
  }

  /** @param {string} id @param {string} text */
  print(id, text) {
    this.say({ type: "content", id, content: { type: "text", text } });
  }

  /** @param {string} id @param {{ error?: string; timedOut?: boolean }} [end] */
  done(id, end = {}) {
    this.say({ type: "done", id, timedOut: false, ...end });
  }

  /** @param {string} id @param {number} requestId @param {string} op */
  ask(id, requestId, op) {
    this.say({
      type: "native",
      id,
      requestId,
      request: { op, args: { n: requestId } },
    });
  }

  /**
   * The supervisor's answer to a driver request of the latest call, once it
   * has come.
   * @param {number} requestId
   */
  async answer(requestId) {
    for (;;) {
      const call = this.sent
        .map((message) => message.type)
        .lastIndexOf("execute");
      const found = this.sent
        .slice(call)
        .find(
          (message) =>
            message.type === "native_result" && message.requestId === requestId,
        );
      if (found) return found;
      await sleep(1);
    }
  }
}

/** A Linux driver client double; requests named in `held` wait for the test. */
class FakeDriver {
  /** @type {[string, unknown][]} */
  requests = [];
  closes = 0;
  /** @type {Map<string, unknown>} */
  failures = new Map();
  /** @type {Map<string, ReturnType<typeof gate>>} */
  held = new Map();
  /** @type {ReturnType<typeof gate> | undefined} */
  closing = undefined;
  /** @type {Error | undefined} the next close fails with it */
  closeError = undefined;

  /** @param {RuntimeContext} context */
  constructor(context) {
    this.context = context;
  }

  /** @param {string} op @param {Readonly<Record<string, unknown>>} [args] */
  async request(op, args = {}) {
    this.requests.push([op, args]);
    await this.held.get(op)?.promise;
    if (this.failures.has(op)) throw this.failures.get(op);
    return { answered: op };
  }

  async close() {
    this.closes += 1;
    for (const waiting of this.held.values())
      waiting.fail(new Error("driver closed"));
    await this.closing?.promise;
    const error = this.closeError;
    this.closeError = undefined;
    if (error) throw error;
  }
}

/** The worker ends every call at once. @type {Behaviour} */
const finishes = (call, worker) => {
  worker.done(call.id);
};

/**
 * A supervisor over worker and driver doubles; `prepare` sets up each new
 * driver.
 * @param {Behaviour} [behaviour]
 * @param {(driver: FakeDriver) => void} [prepare]
 */
function supervised(behaviour = finishes, prepare = () => undefined) {
  /** @type {FakeWorker[]} */
  const workers = [];
  /** @type {FakeDriver[]} */
  const drivers = [];
  const runtime = new Supervisor({
    startWorker: () => {
      const worker = new FakeWorker(behaviour);
      workers.push(worker);
      return worker;
    },
    driverClient: (context) => {
      const driver = new FakeDriver(context);
      prepare(driver);
      drivers.push(driver);
      return driver;
    },
  });
  onTestFinished(() => runtime.end());
  /**
   * @param {Record<string, unknown>} args
   * @param {Partial<RuntimeContext>} [context]
   * @param {AbortSignal} [signal]
   */
  const call = (args, context = {}, signal = undefined) =>
    runtime.execute(args, { ...SESSION, ...context }, signal);
  return { runtime, workers, drivers, call };
}

/**
 * The code and effect of a failed result, or undefined.
 * @param {CallToolResult} result
 */
function codeOf(result) {
  const meta = result._meta?.["computer_use"];
  return meta && typeof meta === "object"
    ? [Reflect.get(meta, "code"), Reflect.get(meta, "effect_status")]
    : undefined;
}

test("code and timeouts are checked before any worker starts", async () => {
  const { workers, call } = supervised();
  /** @type {[Record<string, unknown>, string][]} */
  const refused = [
    [{}, "js expects non-empty JavaScript source"],
    [{ code: null }, "js expects non-empty JavaScript source"],
    [{ code: "\t\n" }, "js expects non-empty JavaScript source"],
    [{ code: "é".repeat(32 * 1024 + 1) }, "code exceeds 64 KiB"],
    [
      { code: "x", timeout_ms: -5 },
      "timeout_ms must be a positive execution timeout",
    ],
    [
      { code: "x", timeout_ms: Number.NaN },
      "timeout_ms must be a positive execution timeout",
    ],
    [
      { code: "x", timeout_ms: Infinity },
      "timeout_ms must be a positive execution timeout",
    ],
    [
      { code: "x", timeout_ms: true },
      "timeout_ms must be a positive execution timeout",
    ],
  ];
  for (const [args, message] of refused) {
    const result = await call(args);
    assert.deepEqual(
      [codeOf(result), output(result)],
      [["INVALID_ARGUMENT", "none"], message],
    );
  }
  assert.equal(workers.length, 0);
  assert.equal((await call({ code: "é".repeat(32 * 1024) })).isError, false);
  await call({ code: "x", timeout_ms: null });
  await call({ code: "x", timeout_ms: 2_147_483_647 });
  assert.deepEqual(
    workers[0]?.sent.flatMap((message) =>
      message.type === "execute" ? [message.timeout] : [],
    ),
    [30_000, 30_000, 2_147_483_647],
  );
});

test("a call goes to the worker with its id, code, timeout and context; only its own output is its result", async () => {
  const { workers, call } = supervised((request, worker) => {
    worker.print("another call", "not mine");
    worker.print(request.id, "mine");
    worker.say({
      type: "content",
      id: request.id,
      content: { type: "image", mimeType: "image/png", data: "AAAA" },
    });
    worker.done(request.id);
    worker.print(request.id, "after the end");
  });
  const result = await call(
    { code: "work()", timeout_ms: 900 },
    { epoch: "e" },
  );
  const [worker] = workers;
  const [sent] = worker?.sent ?? [];
  assert.ok(sent?.type === "execute");
  assert.deepEqual(sent, {
    type: "execute",
    id: sent.id,
    code: "work()",
    timeout: 900,
    context: { ...SESSION, epoch: "e" },
  });
  assert.equal(result.isError, false);
  assert.deepEqual(result.content, [
    { type: "text", text: "mine" },
    { type: "image", mimeType: "image/png", data: "AAAA" },
  ]);
  assert.equal(
    typeof result._meta?.["codex/nodeReplExecutionDurationMs"],
    "number",
  );
  await call({ code: "again()" });
  assert.equal(workers.length, 1);
});

test("what the worker prints itself reaches the running call only", async () => {
  const { workers, call } = supervised((request, worker) => {
    worker.stdout.emit("data", Buffer.from("out "));
    worker.stderr.emit("data", Buffer.from("err"));
    worker.done(request.id);
  });
  assert.equal(output(await call({ code: "1" })), "out err");
  workers[0]?.stdout.emit("data", Buffer.from("between calls"));
  assert.equal(output(await call({ code: "2" })), "out err");
});

test("a JavaScript error keeps the worker and up to 2000 characters of its message", async () => {
  const { workers, call } = supervised((request, worker) => {
    worker.print(request.id, "before ");
    worker.done(request.id, { error: "e".repeat(2500) });
  });
  const result = await call({ code: "throw x" });
  assert.deepEqual(codeOf(result), ["JAVASCRIPT_ERROR", "possible"]);
  assert.equal(output(result), `before \n${"e".repeat(2000)}`);
  await call({ code: "again" });
  assert.deepEqual([workers.length, workers[0]?.kills], [1, 0]);
});

test("a timeout from the worker or from the supervisor's timer restarts the worker", async () => {
  const { workers, call } = supervised((request, worker) => {
    if (request.code === "reported")
      worker.done(request.id, {
        error: "JavaScript execution timed out",
        timedOut: true,
      });
  });
  /** @type {[Record<string, unknown>, number][]} */
  const cases = [
    [{ code: "reported" }, 0],
    [{ code: "never ends", timeout_ms: 20 }, 1],
  ];
  for (const [args, restarted] of cases) {
    const result = await call(args);
    assert.deepEqual(codeOf(result), ["TIMEOUT", "unknown"]);
    assert.equal(
      output(result),
      "JavaScript timed out; state was reset and effects may already have occurred",
    );
    assert.equal(workers[restarted]?.signalCode, "SIGKILL");
  }
  assert.equal(workers.length, 2);
});

test("a worker that fails to start or exits ends the call; an earlier worker's exit changes nothing", async () => {
  const { workers, call } = supervised((request, worker) => {
    if (request.code === "spawn") worker.emit("error", new Error("EAGAIN"));
    if (request.code === "crash") worker.crash(7);
    if (request.code === "fine") worker.done(request.id);
  });
  const unavailable = await call({ code: "spawn" });
  assert.deepEqual(codeOf(unavailable), ["WORKER_UNAVAILABLE", "none"]);
  assert.equal(output(unavailable), "Could not start the JavaScript worker");
  const closed = await call({ code: "crash" });
  assert.deepEqual(codeOf(closed), ["WORKER_CLOSED", "unknown"]);
  assert.equal(output(closed), "JavaScript state was reset");
  const running = call({ code: "slow", timeout_ms: 50 });
  await sleep(10);
  workers[0]?.emit("exit");
  assert.deepEqual(codeOf(await running), ["TIMEOUT", "unknown"]);
  assert.equal(workers.length, 2);
  assert.equal((await call({ code: "fine" })).isError, false);
  assert.equal(workers.length, 3);
});

test("driver requests open one driver execution per call, get their answers and end it", async () => {
  const { workers, drivers, call } = supervised(async (request, worker) => {
    if (request.code === "drive") {
      worker.ask(request.id, 1, "first");
      worker.ask(request.id, 2, "second");
      await worker.answer(2);
    }
    worker.done(request.id);
  });
  await call({ code: "drive" }, { display: ":3" });
  await call({ code: "no driver" });
  await call({ code: "drive" });
  const ids = workers[0]?.sent.flatMap((message) =>
    message.type === "execute" ? [message.id] : [],
  );
  assert.equal(drivers.length, 1);
  assert.deepEqual(drivers[0]?.context, { ...SESSION, display: ":3" });
  assert.deepEqual(drivers[0]?.requests, [
    ["begin", { executionId: ids?.[0] }],
    ["first", { n: 1 }],
    ["second", { n: 2 }],
    ["end", {}],
    ["begin", { executionId: ids?.[2] }],
    ["first", { n: 1 }],
    ["second", { n: 2 }],
    ["end", {}],
  ]);
  assert.deepEqual(await workers[0]?.answer(1), {
    type: "native_result",
    requestId: 1,
    value: { answered: "first" },
  });
});

test("a failed driver request or begin answers the worker with its message", async () => {
  /** @type {SupervisorMessage[]} */
  const answers = [];
  const { drivers, call } = supervised(
    async (request, worker) => {
      worker.ask(request.id, 1, "fails");
      worker.ask(request.id, 2, "throws text");
      answers.push(await worker.answer(1), await worker.answer(2));
      worker.done(request.id);
    },
    (driver) => {
      driver.failures.set("fails", new Error("no such app"));
      driver.failures.set("throws text", "text");
    },
  );
  await call({ code: "1" });
  assert.deepEqual(
    answers.map((answer) => Reflect.get(answer, "error")),
    ["no such app", "Native operation failed"],
  );
  drivers[0]?.failures.set("begin", new Error("begin refused"));
  answers.length = 0;
  await call({ code: "2" });
  assert.deepEqual(
    answers.map((answer) => Reflect.get(answer, "error")),
    ["begin refused", "begin refused"],
  );
});

test("an unconfirmed input cleanup fails a call that succeeded, not one that failed already", async () => {
  const { call } = supervised(
    async (request, worker) => {
      worker.ask(request.id, 1, "op");
      await worker.answer(1);
      worker.done(
        request.id,
        request.code === "throws" ? { error: "own" } : {},
      );
    },
    (driver) => {
      driver.failures.set("end", new Error("end failed"));
    },
  );
  const unconfirmed = await call({ code: "returns" });
  assert.deepEqual(codeOf(unconfirmed), ["CLEANUP_UNCONFIRMED", "unknown"]);
  assert.equal(output(unconfirmed), "Could not confirm desktop input cleanup");
  assert.deepEqual(codeOf(await call({ code: "throws" })), [
    "JAVASCRIPT_ERROR",
    "possible",
  ]);
});

test("a call that ends with driver requests running restarts the worker and the driver", async () => {
  const { workers, drivers, call } = supervised(
    async (request, worker) => {
      worker.ask(request.id, 1, "slow");
      while (!drivers.at(-1)?.requests.some(([op]) => op === "slow"))
        await sleep(1);
      worker.done(request.id, {
        error: "Await every CUA operation before js returns.",
      });
    },
    (driver) => {
      driver.held.set("slow", gate());
    },
  );
  const result = await call({ code: "1" });
  assert.deepEqual(codeOf(result), ["JAVASCRIPT_ERROR", "possible"]);
  assert.deepEqual([workers[0]?.kills, drivers[0]?.closes], [1, 1]);
  // The request failed when the driver closed; its answer went nowhere.
  assert.equal(
    workers[0]?.sent.some((message) => message.type === "native_result"),
    false,
  );
  await call({ code: "2" });
  assert.deepEqual([workers.length, drivers.length], [2, 2]);
});

test("a driver request whose execution begins after its call ended never reaches the driver", async () => {
  const begun = gate();
  const { workers, drivers, call } = supervised(
    (request, worker) => {
      worker.ask(request.id, 1, "late");
      worker.done(request.id);
    },
    (driver) => {
      driver.held.set("begin", begun);
    },
  );
  const result = call({ code: "1" });
  await sleep(10);
  begun.open();
  assert.equal((await result).isError, false);
  assert.deepEqual(
    drivers[0]?.requests.map(([op]) => op),
    ["begin", "end"],
  );
  assert.equal(workers[0]?.sent.length, 1);
});

test("a worker that disconnected gets no answers", async () => {
  const { workers, call } = supervised((request, worker) => {
    worker.connected = false;
    worker.ask(request.id, 1, "op");
    setTimeout(() => {
      worker.done(request.id);
    }, 10);
  });
  await call({ code: "1" });
  assert.deepEqual(
    workers[0]?.sent.map((message) => message.type),
    ["execute"],
  );
});

test("a restarted desktop restarts only the driver and says so before the call's output", async () => {
  const notice =
    "[The desktop restarted since the previous call: its windows are new, so bind apps again with cua.getApp(...). Variables and functions are kept.]\n";
  const { workers, drivers, call } = supervised(async (request, worker) => {
    worker.ask(request.id, 1, "op");
    await worker.answer(1);
    worker.print(request.id, "out");
    worker.done(request.id);
  });
  const texts = async (/** @type {Partial<RuntimeContext>} */ context) =>
    (await call({ code: "1" }, context)).content;
  assert.equal(
    output({ content: await texts({ generation: 1, epoch: "a" }) }),
    "out",
  );
  assert.equal(
    output({ content: await texts({ generation: 1, epoch: "a" }) }),
    "out",
  );
  assert.equal(drivers.length, 1);
  for (const context of [
    { generation: 2, epoch: "a" },
    { generation: 2, epoch: "b" },
  ])
    assert.deepEqual(await texts(context), [
      { type: "text", text: notice },
      { type: "text", text: "out" },
    ]);
  assert.deepEqual(
    drivers.map((driver) => driver.closes),
    [1, 1, 0],
  );
  assert.equal(workers.length, 1);
});

test("calls are refused while one starts, runs or finishes", async () => {
  const closing = gate();
  const ending = gate();
  const { drivers, call } = supervised(async (request, worker) => {
    worker.ask(request.id, 1, "op");
    await worker.answer(1);
    if (request.code !== "hang") worker.done(request.id);
  });
  const busy = async () => codeOf(await call({ code: "2" }));
  await call({ code: "1" }, { generation: 1 });
  // The desktop restarted: the old driver is still closing.
  if (drivers[0]) drivers[0].closing = closing;
  const starting = call({ code: "1" }, { generation: 2 });
  assert.deepEqual(await busy(), ["BUSY", "none"]);
  closing.open();
  assert.equal((await starting).isError, false);
  // The call has ended, but its input cleanup has not.
  drivers[1]?.held.set("end", ending);
  const finishing = call({ code: "1" }, { generation: 2 });
  await sleep(10);
  assert.deepEqual(await busy(), ["BUSY", "none"]);
  ending.open();
  assert.equal((await finishing).isError, false);
  const running = call({ code: "hang", timeout_ms: 60 }, { generation: 2 });
  await sleep(10);
  assert.deepEqual(await busy(), ["BUSY", "none"]);
  assert.deepEqual(codeOf(await running), ["TIMEOUT", "unknown"]);
});

test("a context needs a session and a turn, and the runtime keeps its first session", async () => {
  const { runtime, call } = supervised();
  for (const context of [{ session_id: "" }, { turn_id: "" }]) {
    const result = await call({ code: "1" }, context);
    assert.deepEqual(codeOf(result), ["INVALID_CONTEXT", "none"]);
    assert.equal(
      output(result),
      "A backend session and turn identity are required",
    );
  }
  runtime.bindContext({ ...SESSION, turn_id: "t-2" });
  runtime.bindContext(SESSION);
  assert.throws(
    () => {
      runtime.bindContext({ ...SESSION, session_id: "s-2" });
    },
    {
      code: "INVALID_CONTEXT",
      message: "A runtime cannot change its owning session",
    },
  );
  assert.deepEqual(codeOf(await call({ code: "1" }, { session_id: "s-2" })), [
    "INVALID_CONTEXT",
    "none",
  ]);
  assert.equal((await call({ code: "1" }, { turn_id: "t-3" })).isError, false);
});

test("Stop cancels its own turn's call and fences the turn; other endings cancel any call", async () => {
  const { runtime, call } = supervised(() => undefined);
  const mine = call({ code: "1", timeout_ms: 5000 }, { turn_id: "a" });
  await sleep(5);
  await runtime.endTurn("b", "Stop");
  await runtime.endTurn("", "Stop");
  await sleep(5);
  await runtime.endTurn("a", "Stop");
  const cancelled = await mine;
  assert.deepEqual(codeOf(cancelled), ["CANCELLED", "unknown"]);
  assert.match(
    output(cancelled),
    /^JavaScript was cancelled because the turn ended;/,
  );
  for (const turn of ["a", "b"])
    assert.deepEqual(codeOf(await call({ code: "1" }, { turn_id: turn })), [
      "TURN_ENDED",
      "none",
    ]);
  const other = call({ code: "1", timeout_ms: 5000 }, { turn_id: "c" });
  await sleep(5);
  await runtime.endTurn("unrelated", "SessionEnd");
  assert.deepEqual(codeOf(await other), ["CANCELLED", "unknown"]);
  // An empty turn id fenced nothing: the call fails its context check instead.
  assert.deepEqual(codeOf(await call({ code: "1" }, { turn_id: "" })), [
    "INVALID_CONTEXT",
    "none",
  ]);
});

test("the oldest of more than 256 stopped turns may run again", async () => {
  const { runtime, call } = supervised();
  for (let turn = 0; turn < 257; turn += 1)
    await runtime.endTurn(`stop-${String(turn)}`, "Stop");
  assert.equal(
    (await call({ code: "1" }, { turn_id: "stop-0" })).isError,
    false,
  );
  assert.deepEqual(codeOf(await call({ code: "1" }, { turn_id: "stop-1" })), [
    "TURN_ENDED",
    "none",
  ]);
});

test("an abort cancels the call and restarts the worker; an aborted call never reaches it", async () => {
  const { workers, call } = supervised((request, worker) => {
    if (request.code !== "hang") worker.done(request.id);
  });
  const controller = new AbortController();
  const running = call({ code: "hang" }, {}, controller.signal);
  await sleep(5);
  controller.abort();
  const cancelled = await running;
  assert.deepEqual(codeOf(cancelled), ["CANCELLED", "unknown"]);
  assert.match(output(cancelled), /^JavaScript was cancelled; state was reset/);
  assert.equal(workers[0]?.kills, 1);
  const never = await call({ code: "1" }, {}, AbortSignal.abort());
  assert.deepEqual(codeOf(never), ["CANCELLED", "unknown"]);
  assert.equal(workers[1]?.sent.length, 0);
  const later = new AbortController();
  assert.equal((await call({ code: "1" }, {}, later.signal)).isError, false);
  later.abort();
  assert.equal((await call({ code: "1" })).isError, false);
  assert.deepEqual([workers.length, workers[2]?.kills], [3, 0]);
});

test("reset cancels the call and stops the worker and the driver; end refuses later calls", async () => {
  const { runtime, workers, drivers, call } = supervised((request, worker) => {
    worker.ask(request.id, 1, "op");
  });
  await runtime.reset();
  const running = call({ code: "1" });
  await sleep(10);
  await runtime.reset();
  const reset = await running;
  assert.deepEqual(codeOf(reset), ["CANCELLED", "unknown"]);
  assert.equal(output(reset), "JavaScript state was reset");
  assert.deepEqual([workers[0]?.kills, drivers[0]?.closes], [1, 1]);
  await runtime.end();
  const ended = await call({ code: "1" });
  assert.deepEqual(codeOf(ended), ["TURN_ENDED", "none"]);
  assert.equal(output(ended), "This runtime has ended");
});

test("a worker that already exited is not killed again", async () => {
  const { workers, call } = supervised((request, worker) => {
    worker.signalCode = "SIGTERM";
    worker.done(request.id, { error: "timed out", timedOut: true });
  });
  assert.deepEqual(codeOf(await call({ code: "1" })), ["TIMEOUT", "unknown"]);
  assert.equal(workers[0]?.kills, 0);
});

test("a cleanup that fails is reported as unconfirmed", async () => {
  const { call } = supervised(
    async (request, worker) => {
      worker.ask(request.id, 1, "op");
      await worker.answer(1);
      worker.done(request.id, { error: "timed out", timedOut: true });
    },
    (driver) => {
      driver.closeError = new Error("close failed");
    },
  );
  const result = await call({ code: "1" });
  assert.deepEqual(codeOf(result), ["CLEANUP_UNCONFIRMED", "unknown"]);
  assert.equal(output(result), "Runtime cleanup failed");
});
