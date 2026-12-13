import { onTestFinished, test } from "vitest";
import assert from "node:assert/strict";
import { fork } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdtemp, rm, symlink, truncate, writeFile } from "node:fs/promises";
import { setTimeout as sleep } from "node:timers/promises";
import { WORKER } from "./testUtils.mjs";

/** @typedef {import("../src/protocol.js").WorkerEvent} WorkerEvent */
/** @typedef {Extract<WorkerEvent, { type: "native" }>} NativeEvent */
/** @typedef {{ value: Record<string, unknown> } | { error: string } | undefined} Answer */
/**
 * @typedef {object} Run
 * @property {Extract<WorkerEvent, { type: "content" }>[]} content
 * @property {NativeEvent[]} native
 * @property {string | undefined} error
 * @property {boolean} timedOut
 */

const CONTEXT = { session_id: "s", turn_id: "t" };
const PNG =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=";

/**
 * The worker as the supervisor forks it, driven over IPC.
 */
function worker() {
  const child = fork(WORKER, [], {
    stdio: ["ignore", "pipe", "pipe", "ipc"],
    serialization: "advanced",
  });
  onTestFinished(() => {
    child.kill("SIGKILL");
  });
  /** @type {WorkerEvent[]} */
  const events = [];
  child.on("message", (/** @type {WorkerEvent} */ event) => {
    events.push(event);
  });
  /**
   * Record a driver request of a call and answer it.
   * @param {Run} run
   * @param {NativeEvent} event
   * @param {(request: NativeEvent["request"]) => Answer} answer
   */
  function forward(run, event, answer) {
    run.native.push(event);
    const reply = answer(event.request);
    if (reply)
      child.send({
        type: "native_result",
        requestId: event.requestId,
        ...reply,
      });
  }
  /**
   * Send a call; answer its driver requests with `answer` (undefined: no answer).
   * @param {string} code
   * @param {{ timeout?: number; meta?: Record<string, unknown>; answer?: (request: NativeEvent["request"]) => Answer }} [options]
   * @returns {Promise<Run>}
   */
  async function execute(code, options = {}) {
    const id = randomUUID();
    const answer = options.answer ?? (() => ({ value: {} }));
    child.send({
      type: "execute",
      id,
      code,
      timeout: options.timeout ?? 5000,
      context: { ...CONTEXT, request_meta: options.meta },
    });
    /** @type {Run} */
    const run = { content: [], native: [], error: undefined, timedOut: false };
    for (let seen = 0; ; ) {
      const event = events[seen];
      if (!event) {
        await sleep(5);
        continue;
      }
      seen += 1;
      if (event.id !== id) continue;
      if (event.type === "done")
        return { ...run, error: event.error, timedOut: event.timedOut };
      if (event.type === "content") run.content.push(event);
      else forward(run, event, answer);
    }
  }
  return { child, events, execute };
}

/**
 * The text a call printed, per channel name.
 * @param {Run} run
 */
function texts(run) {
  return run.content.flatMap(({ content, name }) =>
    content.type === "text" ? [[name ?? "", content.text]] : [],
  );
}

/**
 * The image types a call showed.
 * @param {Run} run
 */
function imageTypes(run) {
  return run.content.flatMap(({ content }) =>
    content.type === "image" ? [content.mimeType] : [],
  );
}

/**
 * A temporary folder under /tmp, one of the roots readFile may read.
 */
async function tmpFolder() {
  const folder = await mkdtemp("/tmp/opencuria-cua-worker-");
  onTestFinished(() => rm(folder, { recursive: true, force: true }));
  return folder;
}

test("prints values on their channels and ends console lines before the next output", async () => {
  const { execute } = worker();
  const run = await execute(
    'nodeRepl.write("a", "first"); console.log("x", 1); nodeRepl.write({ b: 2 });',
  );
  assert.equal(run.error, undefined);
  assert.deepEqual(texts(run), [
    ["first", "a"],
    ["", "x 1"],
    ["", "\n"],
    ["", "{ b: 2 }"],
  ]);
});

test("keeps declarations between calls and exposes the call's request metadata", async () => {
  const { execute } = worker();
  await execute("var kept = 41;");
  const run = await execute(
    "nodeRepl.write(`${kept + 1} ${JSON.stringify(nodeRepl.requestMeta)}`)",
    { meta: { chat: "c-1" } },
  );
  assert.deepEqual(texts(run), [["", '42 {"chat":"c-1"}']]);
});

test("asks the supervisor for driver operations and resolves or rejects them by request", async () => {
  const { child, execute } = worker();
  // An answer to no pending request is ignored.
  child.send({ type: "native_result", requestId: 99, value: {} });
  const run = await execute(
    "const windows = await cua.listWindows({ emit: false }); try { await cua.computer.launch_app({ app: 'none' }); } catch (error) { nodeRepl.write(`${windows.length} ${error.message}`); }",
    {
      answer: (request) =>
        request.op === "windows"
          ? { value: { items: [{ id: 1, app: "a", title: "b" }] } }
          : { error: "no such app" },
    },
  );
  assert.equal(run.error, undefined);
  assert.deepEqual(
    run.native.map(({ request }) => request),
    [
      { op: "windows", args: {} },
      { op: "launch_app", args: { app: "none" } },
    ],
  );
  assert.notEqual(run.native[0]?.requestId, run.native[1]?.requestId);
  assert.deepEqual(texts(run).at(-1), ["", "1 no such app"]);
});

test("a call that returns with a driver operation pending fails", async () => {
  const { execute } = worker();
  const run = await execute(
    "void cua.computer.launch_app({ app: 'slow' }); nodeRepl.write('returned');",
    { answer: () => undefined },
  );
  assert.equal(run.error, "Await every CUA operation before js returns.");
  assert.deepEqual(texts(run), [["", "returned"]]);
  assert.equal(run.native.length, 1);
});

test("driver operations and output of an earlier call are refused, also while another runs", async () => {
  const { execute } = worker();
  const late =
    "setTimeout(() => { cua.computer.launch_app({ app: 'late' }).catch((error) => { globalThis.late = error.message; }); try { nodeRepl.write('late'); } catch (error) { globalThis.lateWrite = error.message; } }, DELAY);";
  const report = "nodeRepl.write(`${late} | ${lateWrite}`);";
  const refused =
    "CUA operation outside an active js call | No active JavaScript execution";
  await execute(late.replace("DELAY", "20"));
  await sleep(100);
  const after = await execute(report);
  assert.deepEqual(after.native, []);
  assert.deepEqual(texts(after), [["", refused]]);
  await execute("delete globalThis.late; delete globalThis.lateWrite;");
  await execute(late.replace("DELAY", "50"));
  const during = await execute(
    `await new Promise((resolve) => setTimeout(resolve, 200)); ${report}`,
  );
  assert.deepEqual(during.native, []);
  assert.deepEqual(texts(during), [["", refused]]);
});

test("a call that arrives while another runs is not started", async () => {
  const { child, events, execute } = worker();
  const first = execute(
    "await cua.computer.launch_app({ app: 'wait' }); nodeRepl.write('first');",
    { answer: () => undefined },
  );
  while (!events.some((event) => event.type === "native")) await sleep(5);
  child.send({
    type: "execute",
    id: "second",
    code: "nodeRepl.write('second')",
    timeout: 5000,
    context: CONTEXT,
  });
  await sleep(100);
  const request = events.find((event) => event.type === "native");
  assert.ok(request?.type === "native");
  child.send({
    type: "native_result",
    requestId: request.requestId,
    value: {},
  });
  assert.deepEqual(texts(await first), [["", "first"]]);
  assert.equal(
    events.some((event) => event.id === "second"),
    false,
  );
  assert.deepEqual(texts(await execute("nodeRepl.write('third')")), [
    ["", "third"],
  ]);
});

test("syntax errors name the unexpected token's place and that nothing ran", async () => {
  const { execute } = worker();
  const token = await execute("var never = 1;\nlet x = in;");
  assert.equal(
    token.error,
    "[2:8-2:10]: Unexpected token: 'in' — nothing from this call ran, so none of its declarations exist. Fix the syntax and resend the whole call.",
  );
  const other = await execute("const a = 1; const a = 2;");
  assert.match(
    other.error ?? "",
    /^Identifier 'a' has already been declared — nothing from this call ran/,
  );
  const thrown = await execute("throw new TypeError('bad input')");
  assert.equal(thrown.error, "bad input");
  assert.deepEqual(texts(await execute("nodeRepl.write(typeof never)")), [
    ["", "undefined"],
  ]);
});

test(
  "a call past its timeout ends as timed out and the worker takes the next one",
  { timeout: 10_000 },
  async () => {
    const { execute } = worker();
    const run = await execute("while (true) {}", { timeout: 100 });
    assert.equal(run.error, "JavaScript execution timed out");
    assert.equal(run.timedOut, true);
    assert.deepEqual(texts(await execute("nodeRepl.write('next')")), [
      ["", "next"],
    ]);
  },
);

test("an error whose message speaks of a timeout is no timeout", async () => {
  const { execute } = worker();
  const thrown = await execute(
    "throw new Error('JavaScript execution timed out')",
  );
  assert.equal(thrown.error, "JavaScript execution timed out");
  assert.equal(thrown.timedOut, false);
  const done = await execute("nodeRepl.write('done')");
  assert.equal(done.timedOut, false);
});

test("a promise the code leaves rejected is reported on the call's output; the state stays", async () => {
  const { execute } = worker();
  const run = await execute(
    [
      "var kept = 1;",
      "console.log('before');",
      "Promise.reject(new TypeError('late'));",
      "Promise.reject(42);",
      "await new Promise((resolve) => setTimeout(resolve, 50));",
      "nodeRepl.write('after');",
    ].join("\n"),
  );
  assert.equal(run.error, undefined);
  assert.deepEqual(texts(run), [
    ["", "before"],
    ["", "\nUncaught (in promise) TypeError: late\n"],
    ["", "Uncaught (in promise) 42\n"],
    ["", "after"],
  ]);
  assert.deepEqual(texts(await execute("nodeRepl.write(kept)")), [["", "1"]]);
});

test("a promise rejected between calls neither ends the worker nor reaches a call", async () => {
  const { child, execute } = worker();
  await execute(
    "var kept = 2; setTimeout(() => { Promise.reject(new Error('between')); }, 20);",
  );
  await sleep(200);
  assert.equal(child.exitCode, null);
  assert.deepEqual(texts(await execute("nodeRepl.write(kept)")), [["", "2"]]);
});

test("emitImage takes data URLs, file URLs, bytes and typed bytes, and checks the type", async () => {
  const folder = await tmpFolder();
  const webp = Buffer.concat([
    Buffer.from("RIFF"),
    Buffer.alloc(4),
    Buffer.from("WEBPVP8 "),
  ]);
  await writeFile(`${folder}/image.webp`, webp);
  const { execute } = worker();
  const run = await execute(
    [
      `await nodeRepl.emitImage("data:image/png;base64,${PNG}");`,
      `await nodeRepl.emitImage(${JSON.stringify(`file://${folder}/image.webp`)});`,
      "await nodeRepl.emitImage(new Uint8Array([0xff, 0xd8, 0xff, 0xe0]));",
      "await nodeRepl.emitImage({ bytes: new Uint8Array([1, 2]), mimeType: 'image/png' });",
      "await nodeRepl.emitImage({ bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47]), mimeType: null });",
    ].join("\n"),
  );
  assert.equal(run.error, undefined);
  assert.deepEqual(imageTypes(run), [
    "image/png",
    "image/webp",
    "image/jpeg",
    "image/png",
    "image/png",
  ]);
  const [first] = run.content;
  assert.deepEqual(first?.content, {
    type: "image",
    mimeType: "image/png",
    data: PNG,
    _meta: { "codex/imageDetail": "original" },
  });
});

test("emitImage refuses other inputs and image types", async () => {
  const { execute } = worker();
  /** @type {[string, RegExp][]} */
  const inputs = [
    ["'not an image'", /^emitImage expects a data URL/],
    ["'data:image/gif;base64,R0lG'", /^emitImage expects a data URL/],
    ["42", /^emitImage expects a data URL/],
    ["new Uint8Array([1, 2, 3, 4])", /^Unsupported image format\.$/],
    [
      "{ bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47]), mimeType: 'image/gif' }",
      /^Unsupported image format\.$/,
    ],
    [
      "{ bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47]), mimeType: 5 }",
      /^Unsupported image format\.$/,
    ],
  ];
  for (const [input, error] of inputs) {
    const run = await execute(`await nodeRepl.emitImage(${String(input)})`);
    assert.match(run.error ?? "", error, String(input));
    assert.deepEqual(imageTypes(run), []);
  }
});

test("readFile reads files under the workspace roots as text or bytes", async () => {
  const folder = await tmpFolder();
  await writeFile(`${folder}/text.txt`, "Grüße ✅\nZeile 2");
  const { execute } = worker();
  const file = JSON.stringify(`${folder}/text.txt`);
  const run = await execute(
    `nodeRepl.write(await nodeRepl.readFile(${file})); nodeRepl.write((await nodeRepl.readFile(${file}, { encoding: null })).length, "bytes"); nodeRepl.write(await nodeRepl.readFile(${file}, { encoding: "base64" }), "base64");`,
  );
  assert.deepEqual(texts(run), [
    ["", "Grüße ✅\nZeile 2"],
    ["bytes", String(Buffer.byteLength("Grüße ✅\nZeile 2"))],
    ["base64", Buffer.from("Grüße ✅\nZeile 2").toString("base64")],
  ]);
});

test("readFile refuses other paths, links out of the roots, folders and huge files", async () => {
  const folder = await tmpFolder();
  await symlink("/etc/hostname", `${folder}/link`);
  await writeFile(`${folder}/huge.bin`, "");
  await truncate(`${folder}/huge.bin`, 32 * 1024 * 1024 + 1);
  const { execute } = worker();
  /** @type {[string, RegExp][]} */
  const refused = [
    ["", /^readFile expects a file path\.$/],
    ["/etc/hostname", /^readFile is limited to \/workspace, \/tmp/],
    [`${folder}/link`, /^readFile is limited to/],
    [folder, /is not a regular file\.$/],
    [`${folder}/huge.bin`, /exceeds 32 MiB\.$/],
  ];
  for (const [file, error] of refused) {
    const run = await execute(
      `await nodeRepl.readFile(${JSON.stringify(file)})`,
    );
    assert.match(run.error ?? "", error, file);
  }
});

test("the worker exits when the supervisor disconnects", async () => {
  const { child } = worker();
  const exited = new Promise((resolve) => child.once("exit", resolve));
  child.disconnect();
  assert.equal(await exited, 0);
});
