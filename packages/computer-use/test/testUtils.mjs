/**
 * Helpers shared by the Computer Use runtime tests: tool results, the built
 * server and worker, bundled sources, the fake Linux driver and desktop, and
 * the desktop session environment of the real-desktop tests.
 */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import {
  copyFile,
  mkdtemp,
  readFile,
  readdir,
  rm,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { CallToolResultSchema } from "@modelcontextprotocol/sdk/types.js";
import { build } from "esbuild";
import { onTestFinished } from "vitest";

/** @typedef {import("@modelcontextprotocol/sdk/types.js").CallToolResult} CallToolResult */
/** @typedef {import("@modelcontextprotocol/sdk/types.js").ImageContent} ImageContent */

/** The built MCP server the tests start. */
export const SERVER = fileURLToPath(
  new URL("../dist/server.js", import.meta.url),
);

/** The built JavaScript worker (src/worker.ts) the supervisor forks. */
export const WORKER = fileURLToPath(
  new URL("../dist/worker.js", import.meta.url),
);

/**
 * Whether the real-desktop tests run (they need a workspace desktop). The
 * environment is read where a test runs, never while its file is collected
 * (eslint.collection.ts).
 */
export function hasDesktop() {
  return !!process.env["OPENCURIA_CUA_DESKTOP_TEST"];
}

/** The Chrome the desktop browser tests start (CUA_TEST_CHROME). */
export function chromePath() {
  return process.env["CUA_TEST_CHROME"] ?? "/opt/google/chrome/chrome";
}

/** Where the proprietary reference runtime lies (CUA_REFERENCE_ROOT). */
export function referenceRoot() {
  return (
    process.env["CUA_REFERENCE_ROOT"] ?? "/usr/lib/chatgpt/resources/cua_node"
  );
}

/**
 * The notes of the tests that skip themselves where CI lacks what they need;
 * vitest.config.ts lists each such test (runtimeSkips).
 */
export const NEEDS_DESKTOP =
  "needs a workspace desktop: set OPENCURIA_CUA_DESKTOP_TEST (README)";
export const NEEDS_DESKTOP_CHROME = `${NEEDS_DESKTOP} and Chrome (CUA_TEST_CHROME)`;
export const NEEDS_REFERENCE =
  "needs the proprietary reference runtime (CUA_REFERENCE_ROOT)";

/**
 * A tool call's result as the MCP schema describes it.
 * @param {unknown} result
 * @returns {CallToolResult}
 */
function toolResult(result) {
  return CallToolResultSchema.parse(result);
}

/**
 * The text blocks of a tool result, one per line.
 * @param {unknown} result
 * @returns {string}
 */
export function output(result) {
  return toolResult(result)
    .content.flatMap((block) => (block.type === "text" ? [block.text] : []))
    .join("\n");
}

/**
 * The image blocks of a tool result.
 * @param {unknown} result
 * @returns {ImageContent[]}
 */
export function imageBlocks(result) {
  return toolResult(result).content.flatMap((block) =>
    block.type === "image" ? [block] : [],
  );
}

/**
 * Environment variables of a process, if it is readable.
 * @param {string} pid
 * @returns {Promise<Record<string, string> | undefined>}
 */
async function processEnvironment(pid) {
  try {
    const command = await readFile(`/proc/${pid}/cmdline`, "utf8");
    if (!command.startsWith("xfce4-session\0")) return undefined;
    return Object.fromEntries(
      (await readFile(`/proc/${pid}/environ`, "utf8"))
        .split("\0")
        .filter((entry) => entry.includes("="))
        .map((entry) => [
          entry.slice(0, entry.indexOf("=")),
          entry.slice(entry.indexOf("=") + 1),
        ]),
    );
  } catch {
    return undefined; // The process ended or belongs to someone else.
  }
}

/**
 * The session bus of the xfce session on a display.
 * @param {string | undefined} display
 * @returns {Promise<string | undefined>}
 */
async function desktopSessionBus(display) {
  for (const pid of await readdir("/proc")) {
    if (!/^\d+$/.test(pid)) continue;
    const values = await processEnvironment(pid);
    const bus = values?.["DBUS_SESSION_BUS_ADDRESS"];
    if (values?.["DISPLAY"] === display && bus) return bus;
  }
  return undefined;
}

/**
 * The desktop session's environment with the accessibility bus switched on,
 * as the fixed desktop session does before starting any user application
 * (independently of the MCP driver, to cover apps opened before the agent).
 * @returns {Promise<NodeJS.ProcessEnv>}
 */
export async function desktopEnvironment() {
  /** @type {NodeJS.ProcessEnv} */
  const environment = { ...process.env, NO_AT_BRIDGE: "0" };
  const bus =
    environment["DBUS_SESSION_BUS_ADDRESS"] ||
    (await desktopSessionBus(environment["DISPLAY"]));
  if (bus) environment["DBUS_SESSION_BUS_ADDRESS"] = bus;
  for (const property of ["IsEnabled", "ScreenReaderEnabled"]) {
    execFileSync(
      "gdbus",
      [
        "call",
        "--session",
        "--dest",
        "org.a11y.Bus",
        "--object-path",
        "/org/a11y/bus",
        "--method",
        "org.freedesktop.DBus.Properties.Set",
        "org.a11y.Status",
        property,
        "<true>",
      ],
      { env: environment, timeout: 5000 },
    );
  }
  return environment;
}

/**
 * Environment entries the MCP stdio transport accepts (defined strings only).
 * @param {Record<string, string | undefined>} values
 * @returns {Record<string, string>}
 */
export function definedEnvironment(values) {
  return Object.fromEntries(
    Object.entries(values).flatMap(([key, value]) =>
      value === undefined ? [] : [[key, value]],
    ),
  );
}

/**
 * Call an API method by name with unchecked arguments, as agent code may.
 * @param {object} target
 * @param {string} method
 * @param {unknown[]} args
 * @returns {Promise<unknown>}
 */
export async function callMethod(target, method, args) {
  /** @type {unknown} */
  const fn = Reflect.get(target, method);
  if (typeof fn !== "function") throw new Error(`${method} is not a method`);
  return await Reflect.apply(fn, target, args);
}

/**
 * One ES module of the sources and their imports.
 * @param {URL[]} sources
 * @returns {Promise<string>}
 */
async function bundle(sources) {
  const bundled = await build({
    stdin: {
      contents: sources
        .map(
          (source) => `export * from ${JSON.stringify(fileURLToPath(source))};`,
        )
        .join("\n"),
      resolveDir: fileURLToPath(new URL(".", import.meta.url)),
      loader: "ts",
    },
    bundle: true,
    write: false,
    format: "esm",
    platform: "node",
  });
  const [output] = bundled.outputFiles;
  if (!output) throw new Error("esbuild wrote no bundle");
  return output.text;
}

/**
 * The exports of source modules, imported as they are (Vitest compiles the
 * TypeScript and measures its coverage); the modules of one test file share
 * their imports, so classes shared by several modules keep one identity.
 * @template T The modules' exports, e.g. `typeof import("../src/tree.js")`.
 * @param {...URL} sources e.g. `new URL("../src/tree.ts", import.meta.url)`
 * @returns {Promise<T>}
 */
export async function loadSource(...sources) {
  const modules = await Promise.all(
    sources.map((source) => import(source.href)),
  );
  return Object.assign({}, ...modules);
}

/**
 * Source modules bundled into `directory` and imported from there: the files
 * they start next to themselves (the driver's linux.py, the worker.js) are
 * the ones the test put into that directory.
 * @template T The modules' exports.
 * @param {string} directory
 * @param {...URL} sources
 * @returns {Promise<T>}
 */
export async function loadSourceIn(directory, ...sources) {
  const file = path.join(directory, "bundle.mjs");
  await writeFile(file, await bundle(sources));
  return import(pathToFileURL(file).href);
}

/**
 * A temporary runtime folder as the runner installs it, with the fake Linux
 * driver (test/fixtures/fake_driver.py) as linux.py and the built worker;
 * removed when the test has finished.
 * @returns {Promise<string>}
 */
export async function runtimeFolder() {
  const folder = await mkdtemp(path.join(tmpdir(), "opencuria-cua-test-"));
  onTestFinished(() => rm(folder, { recursive: true, force: true }));
  await copyFile(
    fileURLToPath(new URL("./fixtures/fake_driver.py", import.meta.url)),
    path.join(folder, "linux.py"),
  );
  await copyFile(WORKER, path.join(folder, "worker.js"));
  await writeFile(path.join(folder, "package.json"), '{"type":"module"}\n');
  return folder;
}

/**
 * The requests the fake driver of a runtime folder received, in order.
 * @param {string} folder
 * @returns {Promise<{ op: string; args: Record<string, unknown> }[]>}
 */
export async function driverRequests(folder) {
  let log = "";
  try {
    log = await readFile(path.join(folder, "requests.jsonl"), "utf8");
  } catch {
    return []; // No driver started yet.
  }
  return log
    .split("\n")
    .filter(Boolean)
    .map((line) => {
      const request = JSON.parse(line);
      return { op: String(request.op), args: request.args };
    });
}

/**
 * The agent API (src/api.ts) bundled for Node, as the worker loads it.
 * @returns {Promise<typeof import("../src/api.js").createCua>}
 */
export async function loadCreateCua() {
  /** @type {typeof import("../src/api.js")} */
  const api = await loadSource(new URL("../src/api.ts", import.meta.url));
  return api.createCua;
}

/** @typedef {{ id: number; app: string; title: string; window_type?: string; focused?: boolean }} FakeWindow */
/** @typedef {{ id: string; displayName: string; windows?: FakeWindow[] }} FakeApp */
/** @typedef {ReturnType<typeof treeNode>} FakeNode */
/** @typedef {Record<string, unknown>} FakeArgs */
/**
 * @typedef {object} FakeState
 * @property {FakeWindow[]} windows
 * @property {FakeNode[]} nodes
 * @property {number} reads
 * @property {[string, string][]} failures
 * @property {((state: FakeState) => void) | undefined} onRead
 * @property {{ scale: number; region: number[] | null }} shot what `state` adds to an image
 * @property {{ truncated?: boolean }} tree what `state` adds to the nodes
 */

const ROLES = [
  "push button",
  "menu item",
  "combo box",
  "radio button",
  "check box",
  "entry",
  "frame",
  "dialog",
  "text",
];
/**
 * One accessibility node as the driver reports it; role and name come from
 * the line unless given.
 * @param {number} id
 * @param {string} line
 * @param {{ role?: string; name?: string; parent?: number; depth?: number; value?: string; context?: string; states?: string[]; actions?: string[] }} [extra]
 */
export const treeNode = (id, line, extra = {}) => {
  const role =
    extra.role ??
    ROLES.find((candidate) => line.startsWith(`${candidate} `)) ??
    line.split(" ")[0] ??
    "";
  const name =
    extra.name ??
    line
      .slice(role.length)
      .replace(/^ \([^)]*\)/, "")
      .replace(/,.*$/, "")
      .trim();
  const fields = {
    /** @type {number | null} */
    parent: null,
    depth: 1,
    value: "",
    context: "",
    states: ["enabled"],
    /** @type {string[]} */
    actions: [],
    ...extra,
  };
  return {
    id,
    parent: fields.parent,
    depth: fields.depth,
    role,
    name,
    value: fields.value,
    description: "",
    context: fields.context,
    states: fields.states,
    actions: fields.actions,
    line,
  };
};

/**
 * Replies of the fake driver per operation.
 * @param {FakeState} state
 * @param {FakeApp[]} apps
 * @returns {Map<string, (args: FakeArgs) => FakeArgs>}
 */
function fakeReplies(state, apps) {
  /** @type {[string, (args: FakeArgs) => FakeArgs][]} */
  const entries = [
    ["windows", () => ({ items: state.windows })],
    ["apps", () => ({ items: apps })],
    [
      "launch_app",
      () => {
        state.windows = [
          ...state.windows,
          { id: 9, app: "Mousepad", title: "Untitled - Mousepad" },
        ];
        return {};
      },
    ],
    ["bind", (args) => ({ identity: `bound-${String(args["windowId"])}` })],
    [
      "state",
      (args) => {
        state.reads++;
        if (state.onRead) state.onRead(state);
        const result = { source: "at_spi", nodes: state.nodes, ...state.tree };
        if (args["image"])
          Object.assign(result, {
            image: Buffer.from([1, 2]).toString("base64"),
            width: 2,
            height: 1,
            ...state.shot,
          });
        return result;
      },
    ],
    ["set_value", (args) => ({ value: args["value"] })],
    [
      "choose_files",
      (args) => ({ files: [args["paths"]].flat(), dialog: "Open Files" }),
    ],
    ["drop_files", (args) => ({ files: [args["paths"]].flat() })],
    ["bounds", () => ({ x: 1, y: 2, width: 3, height: 4 })],
    [
      "type_characters",
      (args) => ({ charactersSent: String(args["text"]).length }),
    ],
  ];
  return new Map(entries);
}

/**
 * A fake Linux driver with windows, installed apps and one window's tree, and
 * the output an agent API writes. Every driver call is recorded.
 * @param {{ windows?: FakeWindow[]; apps?: FakeApp[]; nodes?: FakeNode[] }} [options]
 */
export function fakeDesktop({
  windows = [{ id: 5, app: "Chrome", title: "Form - Chrome" }],
  apps = [],
  nodes,
} = {}) {
  /** @type {[string, FakeArgs][]} */
  const calls = [];
  /** @type {string[]} */
  const output = [];
  /** @type {[string | undefined, string][]} */
  const writes = [];
  /** @type {FakeState} */
  const state = {
    windows,
    nodes: nodes ?? [
      treeNode(1, "frame Form", { depth: 0, name: "Form" }),
      treeNode(2, "text Keywords", {
        parent: 1,
        role: "static",
        name: "Keywords",
      }),
      treeNode(3, "entry (settable) Keywords", {
        parent: 1,
        states: ["enabled", "editable", "settable", "focusable"],
      }),
      treeNode(4, "push button Save", { parent: 1, actions: ["press"] }),
      treeNode(5, "push button Save draft", { parent: 1, actions: ["press"] }),
    ],
    reads: 0,
    failures: [],
    onRead: undefined,
    shot: { scale: 1, region: null },
    tree: {},
  };
  const replies = fakeReplies(state, apps);
  /**
   * @param {string} op
   * @param {FakeArgs} [args]
   */
  const native = async (op, args = {}) => {
    calls.push([op, args]);
    const failure = state.failures[0];
    if (failure && failure[0] === op) {
      state.failures.shift();
      throw new Error(failure[1]);
    }
    return (replies.get(op) ?? (() => ({})))(args);
  };
  /**
   * @param {unknown} value
   * @param {string} [name]
   */
  const write = (value, name) => {
    output.push(String(value));
    writes.push([name, String(value)]);
  };
  /** Shows an image (the fake only notes it). */
  const emitImage = async () => {
    output.push("[image]");
  };
  return {
    native,
    write,
    emitImage,
    calls,
    writes,
    output,
    state,
    /** The argument `key` of the last driver call. @param {string} key */
    arg: (key) => {
      const call = calls.at(-1);
      assert.ok(call);
      return call[1][key];
    },
    /** The last text the API wrote. */
    last: () => output.at(-1) ?? "",
    printed: () =>
      output.filter((text) => !text.startsWith("## Computer Use")).join(""),
  };
}

/** Whether PyQt5 is installed for the Qt fixtures. */
export function hasPyQt() {
  try {
    execFileSync("/usr/bin/python3", ["-c", "import PyQt5"], {
      stdio: "ignore",
    });
    return true;
  } catch {
    return false;
  }
}
