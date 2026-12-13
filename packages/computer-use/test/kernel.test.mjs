import { test } from "vitest";
import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/kernel.js") & typeof import("../src/nodeRepl.js")} */
const { Kernel, readWorkspaceFile } = await loadSource(
  new URL("../src/kernel.ts", import.meta.url),
  new URL("../src/nodeRepl.ts", import.meta.url),
);

/** @typedef {import("../src/protocol.js").WorkerEvent} WorkerEvent */
/** @typedef {import("../src/kernel.js").Kernel["globals"]} Globals */
/** @typedef {{ op: string; args: Readonly<Record<string, unknown>> }} DriverRequest */
/** @typedef {{ value: Record<string, unknown> } | { error: string } | undefined} Answer */
/** @typedef {[Error | null, object | undefined]} Reply what the inspector answers an evaluation */
/** @typedef {(globals: Globals) => Reply | Promise<Reply>} Script */

const CONTEXT = { session_id: "s", turn_id: "t" };
/** @type {Reply} */
const RETURNED = [null, { result: { type: "undefined" } }];
const PNG = [0x89, 0x50, 0x4e, 0x47];

/**
 * Exception details as V8 reports a call's exception.
 * @param {Record<string, unknown>} fields
 * @returns {Reply}
 */
const threw = (fields) => [
  null,
  {
    exceptionDetails: {
      text: "Uncaught",
      lineNumber: 0,
      columnNumber: 0,
      ...fields,
    },
  },
];

/**
 * An inspector double: it runs a call's code as the script of that name, with
 * the kernel's globals and in the call's async context, and answers what the
 * script returns.
 * @param {Record<string, Script>} scripts
 * @param {() => Globals} globals
 */
function inspectorOf(scripts, globals) {
  /** @type {[string, object | undefined][]} */
  const posts = [];
  return {
    posts,
    /**
     * @param {string} method
     * @param {object} [params]
     * @param {(error: Error | null, result?: object) => void} [callback]
     */
    post(method, params, callback) {
      posts.push([method, params]);
      if (method !== "Runtime.evaluate") return;
      const script = scripts[String(Reflect.get(params ?? {}, "expression"))];
      assert.ok(script && callback, "unknown script");
      void Promise.resolve(script(globals())).then(([error, result]) => {
        callback(error, result);
      });
    },
  };
}

/**
 * A kernel over the inspector double whose driver requests are answered by
 * `answer`; `channel.connected` says whether the supervisor is connected.
 * @param {Record<string, Script>} scripts
 * @param {{ answer?: (request: DriverRequest) => Answer }} [options]
 */
function kernelWith(scripts, options = {}) {
  /** @type {WorkerEvent[]} */
  const events = [];
  const answer = options.answer ?? (() => ({ value: {} }));
  const inspector = inspectorOf(scripts, () => kernel.globals);
  const channel = {
    connected: true,
    /** @param {WorkerEvent} event */
    send: (event) => {
      events.push(event);
      const reply = event.type === "native" ? answer(event.request) : undefined;
      if (event.type === "native" && reply)
        kernel.receive({
          type: "native_result",
          requestId: event.requestId,
          ...reply,
        });
    },
  };
  const kernel = new Kernel(inspector, channel);
  const { posts } = inspector;
  let calls = 0;
  /**
   * Start a call of a script; resolves with how it ended and what it printed.
   * @param {string} code
   * @param {{ timeout?: number; meta?: Record<string, unknown> }} [call]
   */
  async function run(code, call = {}) {
    const id = `call-${String(++calls)}`;
    kernel.receive({
      type: "execute",
      id,
      code,
      timeout: call.timeout ?? 5000,
      context: { ...CONTEXT, request_meta: call.meta },
    });
    for (;;) {
      const done = events.find(
        (event) => event.type === "done" && event.id === id,
      );
      if (done?.type === "done")
        return { id, error: done.error, timedOut: done.timedOut };
      await sleep(1);
    }
  }
  /**
   * The text a call printed, as [channel, text] pairs.
   * @param {string} id
   */
  const printed = (id) =>
    events.flatMap((event) =>
      event.type === "content" &&
      event.id === id &&
      event.content.type === "text"
        ? [[event.name ?? "", event.content.text]]
        : [],
    );
  return { kernel, channel, events, posts, run, printed };
}

test("writes and console lines go to the call's output; a console line ends before the next output", async () => {
  const { run, printed } = kernelWith({
    print: ({ nodeRepl, console: log }) => {
      nodeRepl.write("a", "first");
      log.log("x", 1);
      log.info("%s!", "i");
      nodeRepl.write({ b: 2 });
      log.dir({ c: [1] });
      log.warn("w");
      log.error("e");
      log.debug("d");
      return RETURNED;
    },
    next: ({ nodeRepl }) => {
      nodeRepl.write("next");
      return RETURNED;
    },
  });
  const first = await run("print");
  assert.equal(first.error, undefined);
  assert.deepEqual(printed(first.id), [
    ["first", "a"],
    ["", "x 1"],
    ["", "\n"],
    ["", "i!"],
    ["", "\n"],
    ["", "{ b: 2 }"],
    ["", "{ c: [ 1 ] }"],
    ["", "\n"],
    ["", "w"],
    ["", "\n"],
    ["", "e"],
    ["", "\n"],
    ["", "d"],
  ]);
  // The open console line of the previous call ends with that call.
  assert.deepEqual(printed((await run("next")).id), [["", "next"]]);
});

test("the request metadata is the running call's; between calls there is none", async () => {
  const { kernel, run, printed } = kernelWith({
    meta: ({ nodeRepl }) => {
      nodeRepl.write(JSON.stringify(nodeRepl.requestMeta));
      return RETURNED;
    },
  });
  const call = await run("meta", { meta: { chat: "c-1" } });
  assert.deepEqual(printed(call.id), [["", '{"chat":"c-1"}']]);
  assert.equal(kernel.globals.nodeRepl.requestMeta, undefined);
});

test("driver requests go to the supervisor by request id and settle with their answers", async () => {
  const { kernel, events, run, printed } = kernelWith(
    {
      drive: async ({ cua, nodeRepl }) => {
        await cua.computer.launch_app({ app: "ok" });
        await cua.computer
          .launch_app({ app: "missing" })
          .catch((/** @type {Error} */ error) => {
            nodeRepl.write(error.message);
          });
        return RETURNED;
      },
    },
    {
      answer: (request) =>
        request.args["app"] === "ok"
          ? { value: { launched: true } }
          : { error: "no such app" },
    },
  );
  // Answers to no pending request are ignored.
  kernel.receive({ type: "native_result", requestId: 1, value: {} });
  const call = await run("drive");
  kernel.receive({ type: "native_result", requestId: 2, error: "late" });
  assert.equal(call.error, undefined);
  assert.deepEqual(
    events.flatMap((event) =>
      event.type === "native"
        ? [[event.id, event.requestId, event.request.op, event.request.args]]
        : [],
    ),
    [
      [call.id, 1, "launch_app", { app: "ok" }],
      [call.id, 2, "launch_app", { app: "missing" }],
    ],
  );
  assert.deepEqual(printed(call.id), [["", "no such app"]]);
});

test("a call that returns with a driver request pending fails unless it failed already; the request is rejected", async () => {
  /** @type {string[]} */
  const ended = [];
  /** @param {Globals} globals */
  const leave = ({ cua }) => {
    cua.computer
      .launch_app({ app: "slow" })
      .catch((/** @type {Error} */ error) => {
        ended.push(error.message);
      });
  };
  const { kernel, run } = kernelWith(
    {
      returns: (globals) => {
        leave(globals);
        return RETURNED;
      },
      throws: (globals) => {
        leave(globals);
        return threw({ exception: { description: "Error: own failure" } });
      },
    },
    { answer: () => undefined },
  );
  const returned = await run("returns");
  assert.equal(returned.error, "Await every CUA operation before js returns.");
  const thrown = await run("throws");
  assert.equal(thrown.error, "own failure");
  await sleep(1);
  assert.deepEqual(ended, [
    "JavaScript execution ended",
    "JavaScript execution ended",
  ]);
  // Its answer arrives too late and changes nothing.
  kernel.receive({ type: "native_result", requestId: 1, value: {} });
});

test("output and driver requests from outside the running call are refused", async () => {
  /** @type {string[]} */
  const refused = [];
  /** @param {unknown} error */
  const note = (error) => {
    refused.push(error instanceof Error ? error.message : String(error));
  };
  /** @param {Globals} globals @param {number} delay */
  const later = ({ cua, nodeRepl }, delay) => {
    setTimeout(() => {
      try {
        nodeRepl.write("late");
      } catch (error) {
        note(error);
      }
      cua.computer.launch_app({ app: "late" }).catch(note);
    }, delay);
    return RETURNED;
  };
  const { kernel, events, run, printed } = kernelWith({
    soon: (globals) => later(globals, 0),
    delayed: (globals) => later(globals, 10),
    waits: async () => {
      await sleep(60);
      return RETURNED;
    },
  });
  await run("soon");
  await sleep(20);
  const overlapped = await run("delayed");
  const waiting = await run("waits");
  assert.deepEqual(printed(overlapped.id), []);
  assert.deepEqual(printed(waiting.id), []);
  assert.equal(
    events.some((event) => event.type === "native"),
    false,
  );
  assert.deepEqual(refused, [
    "No active JavaScript execution",
    "CUA operation outside an active js call",
    "No active JavaScript execution",
    "CUA operation outside an active js call",
  ]);
  assert.throws(() => {
    kernel.globals.console.log("outside");
  }, /^Error: No active JavaScript execution$/);
  await assert.rejects(kernel.globals.nodeRepl.emitImage(new Uint8Array(PNG)), {
    message: "No active JavaScript execution",
  });
});

test("a call that arrives while another runs is not started", async () => {
  const { kernel, events, posts, run, printed } = kernelWith({
    slow: async ({ nodeRepl }) => {
      await sleep(30);
      nodeRepl.write("slow");
      return RETURNED;
    },
    other: ({ nodeRepl }) => {
      nodeRepl.write("other");
      return RETURNED;
    },
  });
  const slow = run("slow");
  kernel.receive({
    type: "execute",
    id: "skipped",
    code: "other",
    timeout: 5000,
    context: CONTEXT,
  });
  assert.deepEqual(printed((await slow).id), [["", "slow"]]);
  assert.equal(
    events.some((event) => event.id === "skipped"),
    false,
  );
  assert.equal(
    posts.filter(([method]) => method === "Runtime.evaluate").length,
    1,
  );
  assert.deepEqual(printed((await run("other")).id), [["", "other"]]);
});

test("a call runs in REPL mode in its own object group, which is released when it ends", async () => {
  const { posts, run } = kernelWith({ code: () => RETURNED });
  const call = await run("code", { timeout: 1234 });
  assert.deepEqual(posts, [
    [
      "Runtime.evaluate",
      {
        expression: "code",
        replMode: true,
        awaitPromise: true,
        timeout: 1234,
        objectGroup: call.id,
      },
    ],
    ["Runtime.releaseObjectGroup", { objectGroup: call.id }],
    ["Runtime.discardConsoleEntries", undefined],
  ]);
});

test("a call ends with its exception's message, the inspector's error, or a timeout", async () => {
  const suffix =
    " — nothing from this call ran, so none of its declarations exist. Fix the syntax and resend the whole call.";
  /** @type {[string, Script, number, string | undefined, boolean][]} */
  const cases = [
    ["returns", () => RETURNED, 5000, undefined, false],
    ["no result", () => [null, undefined], 5000, undefined, false],
    [
      "TypeError",
      () =>
        threw({
          exception: {
            className: "TypeError",
            description: "TypeError: bad input\n    at <anonymous>:1:7",
          },
        }),
      5000,
      "bad input",
      false,
    ],
    [
      "text only",
      () => threw({ text: "Uncaught ReferenceError: x is not defined" }),
      5000,
      "x is not defined",
      false,
    ],
    [
      "not an Error",
      () => threw({ exception: { type: "number", description: "42" } }),
      5000,
      "42",
      false,
    ],
    [
      "several lines",
      () =>
        threw({ exception: { description: "Error: two\nlines\n    at x" } }),
      5000,
      "two\nlines",
      false,
    ],
    [
      "unexpected token",
      () =>
        threw({
          lineNumber: 1,
          columnNumber: 8,
          exception: {
            className: "SyntaxError",
            description: "SyntaxError: Unexpected token 'in'",
          },
        }),
      5000,
      `[2:8-2:10]: Unexpected token: 'in'${suffix}`,
      false,
    ],
    [
      "other syntax error",
      () =>
        threw({
          exception: {
            className: "SyntaxError",
            description:
              "SyntaxError: Identifier 'a' has already been declared",
          },
        }),
      5000,
      `Identifier 'a' has already been declared${suffix}`,
      false,
    ],
    [
      "malformed details",
      () => [null, { exceptionDetails: { text: "Uncaught", lineNumber: 0 } }],
      5000,
      undefined,
      false,
    ],
    [
      "inspector error",
      () => [new Error("Internal error"), { exceptionDetails: {} }],
      5000,
      "Internal error",
      false,
    ],
    [
      "past the timeout",
      async () => {
        await sleep(15);
        return [new Error("Internal error"), undefined];
      },
      5,
      "JavaScript execution timed out",
      true,
    ],
    [
      "ended by V8 just before the timeout by this clock",
      async () => {
        await sleep(97);
        return [new Error("Internal error"), undefined];
      },
      100,
      "JavaScript execution timed out",
      true,
    ],
    [
      "exception past the timeout",
      async () => {
        await sleep(15);
        return threw({ exception: { description: "Error: slow" } });
      },
      5,
      "slow",
      false,
    ],
  ];
  const { run } = kernelWith(
    Object.fromEntries(cases.map(([name, script]) => [name, script])),
  );
  for (const [name, , timeout, error, timedOut] of cases) {
    const call = await run(name, { timeout });
    assert.deepEqual([call.error, call.timedOut], [error, timedOut], name);
  }
});

test("a promise left rejected is reported on the running call's output; between calls nothing is sent", async () => {
  const { kernel, events, run, printed } = kernelWith({
    rejects: ({ nodeRepl, console: log }) => {
      log.log("before");
      kernel.reportRejection(new TypeError("late"));
      kernel.reportRejection(Object.assign(new Error("own"), { name: "Own" }));
      kernel.reportRejection(42);
      kernel.reportRejection("text");
      nodeRepl.write("after");
      return RETURNED;
    },
  });
  const call = await run("rejects");
  assert.deepEqual(printed(call.id), [
    ["", "before"],
    ["", "\nUncaught (in promise) TypeError: late\n"],
    ["", "Uncaught (in promise) Own: own\n"],
    ["", "Uncaught (in promise) 42\n"],
    ["", "Uncaught (in promise) 'text'\n"],
    ["", "after"],
  ]);
  const sent = events.length;
  kernel.reportRejection(new Error("between"));
  assert.equal(events.length, sent);
});

test("nothing is sent while the supervisor is disconnected, or without an IPC channel", async () => {
  const { channel, run, printed } = kernelWith({
    flips: ({ nodeRepl }) => {
      channel.connected = false;
      nodeRepl.write("lost");
      channel.connected = true;
      nodeRepl.write("kept");
      return RETURNED;
    },
  });
  assert.deepEqual(printed((await run("flips")).id), [["", "kept"]]);
  const inspector = inspectorOf(
    { code: () => RETURNED },
    () => without.globals,
  );
  const without = new Kernel(inspector, { connected: true });
  without.receive({
    type: "execute",
    id: "alone",
    code: "code",
    timeout: 5000,
    context: CONTEXT,
  });
  await sleep(5);
  assert.deepEqual(
    inspector.posts.map(([method]) => method),
    [
      "Runtime.evaluate",
      "Runtime.releaseObjectGroup",
      "Runtime.discardConsoleEntries",
    ],
  );
});

test("emitImage shows an image on the call's output; its refusals reach the code", async () => {
  const { events, run, printed } = kernelWith({
    images: async ({ nodeRepl }) => {
      await nodeRepl.emitImage(new Uint8Array(PNG));
      await nodeRepl
        .emitImage("not an image")
        .catch((/** @type {Error} */ error) => {
          nodeRepl.write(error.message);
        });
      return RETURNED;
    },
  });
  const call = await run("images");
  assert.deepEqual(
    events.flatMap((event) =>
      event.type === "content" && event.content.type === "image"
        ? [event.content]
        : [],
    ),
    [
      {
        type: "image",
        mimeType: "image/png",
        data: Buffer.from(PNG).toString("base64"),
        _meta: { "codex/imageDetail": "original" },
      },
    ],
  );
  assert.match(printed(call.id)[0]?.[1] ?? "", /^emitImage expects a data URL/);
});

test("agent code gets the CUA API, a frozen nodeRepl with readFile and a frozen console", () => {
  const { kernel } = kernelWith({});
  const { cua, nodeRepl, console: log } = kernel.globals;
  assert.equal(cua.computer.target, "linux");
  assert.equal(nodeRepl.readFile, readWorkspaceFile);
  assert.ok(Object.isFrozen(nodeRepl) && Object.isFrozen(log));
  assert.deepEqual(Object.keys(log), [
    "log",
    "info",
    "debug",
    "error",
    "warn",
    "dir",
  ]);
});
