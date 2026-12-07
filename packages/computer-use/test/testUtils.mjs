/**
 * Helpers shared by the Computer Use runtime tests: tool results, the built
 * server and the desktop session environment of the real-desktop tests.
 */
import { execFileSync } from "node:child_process";
import { readFile, readdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { CallToolResultSchema } from "@modelcontextprotocol/sdk/types.js";
import { build } from "esbuild";

/** @typedef {import("@modelcontextprotocol/sdk/types.js").CallToolResult} CallToolResult */
/** @typedef {import("@modelcontextprotocol/sdk/types.js").ImageContent} ImageContent */

/** The built MCP server the tests start. */
export const SERVER = fileURLToPath(
  new URL("../dist/server.js", import.meta.url),
);

/** Whether the real-desktop tests run (they need a workspace desktop). */
export const DESKTOP = !!process.env["OPENCURIA_CUA_DESKTOP_TEST"];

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
 * Source modules bundled together with their imports, as the tests import
 * them: classes shared by several modules keep one identity.
 * @template T The modules' exports, e.g. `typeof import("../src/tree.js")`.
 * @param {...URL} sources e.g. `new URL("../src/tree.ts", import.meta.url)`
 * @returns {Promise<T>}
 */
export async function loadSource(...sources) {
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
  const [bundle] = bundled.outputFiles;
  if (!bundle) throw new Error("esbuild wrote no bundle");
  return import(
    `data:text/javascript;base64,${Buffer.from(bundle.text).toString("base64")}`
  );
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
