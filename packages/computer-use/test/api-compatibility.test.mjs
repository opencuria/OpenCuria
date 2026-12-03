import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { loadCreateCua } from "./support.mjs";

const root =
  process.env["CUA_REFERENCE_ROOT"] ?? "/usr/lib/chatgpt/resources/cua_node";
const bindingPath = `${root}/lib/node_modules/@oai/cua/dist/lib/js/oai_js_cua/src/tinysky_alt/bind_linux_app.js`;
/**
 * @param {unknown} value
 * @returns {unknown}
 */
const normalize = (value) =>
  value instanceof Uint8Array
    ? [...value]
    : value && typeof value === "object"
      ? Object.fromEntries(
          Object.entries(value).map(([key, item]) => [key, normalize(item)]),
        )
      : value;

/**
 * Call an API method by name, as agent code may.
 * @param {object} app
 * @param {string} method
 * @param {unknown[]} args
 * @returns {Promise<unknown>}
 */
async function callMethod(app, method, args) {
  /** @type {unknown} */
  const fn = Reflect.get(app, method);
  if (typeof fn !== "function") throw new Error(`${method} is not a method`);
  return await Reflect.apply(fn, app, args);
}

test(
  "same native app inputs produce the reference observations, return values and validation errors",
  {
    skip: !existsSync(bindingPath),
  },
  async (t) => {
    const createCua = await loadCreateCua();
    const { bind_linux_app } = await import(pathToFileURL(bindingPath).href);
    const bytes = Uint8Array.from([1, 2, 3]);
    const text = "0 frame Example";
    /** @type {object[]} */
    let emitted = [];
    /**
     * @param {unknown} value
     * @param {string} [name]
     */
    const write = (value, name) => {
      emitted.push({ value, name });
    };
    /** @param {Uint8Array} value */
    const emitImage = async (value) => {
      emitted.push({ image: [...value] });
    };
    const previous = Reflect.get(globalThis, "nodeRepl");
    Reflect.set(globalThis, "nodeRepl", { write, emitImage });
    t.after(() => {
      Reflect.set(globalThis, "nodeRepl", previous);
    });
    const window = { id: 42 };
    const sky = {
      get_window_state: async () => ({
        window,
        ax_tree_source: "at_spi",
        ax_tree: { to_string: () => text },
        screenshots: [{ bytes }],
      }),
      type_characters: async () => 2,
      ...Object.fromEntries(
        [
          "click",
          "drag",
          "scroll",
          "type_text",
          "press_key",
          "perform_secondary_action",
        ].map((method) => [method, async () => undefined]),
      ),
    };
    const reference = bind_linux_app(sky, window);
    /**
     * @param {string} op
     * @param {Record<string, unknown>} [args]
     */
    const native = async (op, args = {}) => {
      if (op === "windows") return { items: [window] };
      if (op === "bind") return { identity: "window" };
      if (op === "state")
        return {
          source: "at_spi",
          nodes: [
            {
              id: 0,
              parent: null,
              depth: 0,
              role: "frame",
              name: "Example",
              value: "",
              description: "",
              context: "",
              states: [],
              actions: [],
              line: "frame Example",
            },
          ],
          ...(args["image"]
            ? {
                image: Buffer.from(bytes).toString("base64"),
                width: 1,
                height: 1,
                scale: 1,
                region: null,
              }
            : {}),
        };
      if (op === "type_characters") return { charactersSent: 2 };
      return {};
    };
    const actual = await createCua(native, write, emitImage).getApp({
      windowId: 42,
    });
    /** @type {[string, unknown[]][]} */
    const calls = [
      ["getAXState", []],
      ["getAXState", [{ emit: false }]],
      ["getScreenshot", []],
      ["getScreenshot", [{ emit: false }]],
      ["getAXStateAndScreenshot", []],
      ["getAXStateAndScreenshot", [{ emit: false }]],
      // OpenCuria intentionally extends the reference: element targets accept
      // durationMs/key, and Linux implements setValue/selectText (not compared).
      [
        "click",
        [[20, 30], { mouseButton: "right", durationMs: 20, key: "shift" }],
      ],
      ["click", [[1, 2], { durationMs: -1 }]],
      ["scroll", [[10, 20], "down", { pixels: 120 }]],
      ["scroll", [3, "down", 1]],
      ["scroll", [[10, 20], "down", { pixels: 0 }]],
      ["pressKey", ["ctrl+a", { durationMs: 10 }]],
      ["pressKey", ["a", { durationMs: -1 }]],
      ["paste", ["hello"]],
      ["paste", ["hello", { format: "html" }]],
      ["typeText", ["hello", 2]],
      ["typeCharacters", ["20"]],
      ["performSecondaryAction", [2, "activate"]],
      [
        "drag",
        [
          [10, 20],
          [30, 40],
        ],
      ],
    ];
    for (const [method, args] of calls) {
      /** @param {object} app */
      async function observe(app) {
        emitted = [];
        try {
          return {
            value: normalize(await callMethod(app, method, args)),
            emitted,
          };
        } catch (error) {
          return {
            error: error instanceof Error ? error.message : String(error),
            emitted,
          };
        }
      }
      const expected = await observe(reference);
      const result = await observe(actual);
      assert.deepEqual(result, expected, `${method}(${JSON.stringify(args)})`);
    }
  },
);
