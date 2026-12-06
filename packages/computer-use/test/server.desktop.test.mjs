import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { existsSync } from "node:fs";
import { createInterface } from "node:readline";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import {
  DESKTOP,
  SERVER,
  definedEnvironment,
  imageBlocks,
  output,
} from "./testUtils.mjs";

/** @typedef {(code: string, expectError?: boolean) => Promise<unknown>} Js */

/**
 * Start the GTK fixture window and a runtime connected to the desktop.
 * @param {import("node:test").TestContext} t
 */
async function startFixture(t) {
  const directory = await mkdtemp(`${tmpdir()}/opencuria-cua-test-`);
  const title = `OpenCuria desktop contract ${String(process.pid)}`;
  const resultFile = `${directory}/saved.txt`;
  const authority = `${directory}/empty-xauthority`;
  await writeFile(authority, "");
  const fixture = spawn(
    "/usr/bin/python3",
    [fileURLToPath(new URL("./fixtures/gtk.py", import.meta.url))],
    {
      env: {
        ...process.env,
        CUA_TEST_TITLE: title,
        CUA_TEST_RESULT: resultFile,
        NO_AT_BRIDGE: "0",
      },
      stdio: "ignore",
    },
  );
  const client = new Client({ name: "real-desktop-contract", version: "1" });
  t.after(async () => {
    await client.close();
    fixture.kill();
    await rm(directory, { recursive: true, force: true });
  });
  await client.connect(
    new StdioClientTransport({
      command: process.execPath,
      args: [SERVER],
      env: definedEnvironment({
        DISPLAY: process.env["DISPLAY"],
        XAUTHORITY: process.env["XAUTHORITY"] ?? authority,
        DBUS_SESSION_BUS_ADDRESS: process.env["DBUS_SESSION_BUS_ADDRESS"],
        OPENCURIA_CUA_SESSION_ID: title,
        OPENCURIA_CUA_TURN_ID: title,
      }),
      stderr: "pipe",
    }),
  );
  /** @type {Js} */
  async function js(code, expectError = false) {
    const result = await client.callTool({ name: "js", arguments: { code } });
    assert.equal(!!result.isError, expectError, output(result));
    return result;
  }
  return { client, js, title, resultFile };
}

/**
 * Bind the fixture window as `app` and return its first state.
 * @param {Js} js
 * @param {string} title
 */
async function bindFixture(js, title) {
  let inventory;
  for (let tries = 0; tries < 50; tries++) {
    inventory = await js(
      "nodeRepl.write(await cua.listWindows({emit:false}));",
    );
    if (output(inventory).includes(title)) break;
    await sleep(100);
  }
  assert.match(output(inventory), new RegExp(title));
  await js(
    `var window = (await cua.listWindows({emit:false})).find(w=>w.title === ${JSON.stringify(title)}); var app = await cua.getApp({windowId:window.id});`,
  );
  const state = output(
    await js(
      "var state = await app.getAXState({emit:false}); nodeRepl.write(state);",
    ),
  );
  assert.match(state, /Accessibility source: at_spi/);
  return state;
}

/** @param {string} line */
const describeLine = (line) =>
  line
    .trim()
    .replace(/^\d+ /, "")
    .replace(/ \([^)]*\)/, "")
    .replace(/, Secondary Actions: .*$/, "");

/**
 * OpenCuria's tree is intentionally more compact (unnamed wrappers and
 * implied default actions are omitted), but it must show every element the
 * reference names, with the same role, in no more lines.
 * @param {string} state
 * @param {string} reference
 */
function assertCoversReference(state, reference) {
  const ours = new Set(state.split("\n").slice(1).map(describeLine));
  for (const line of reference.split("\n").slice(1).map(describeLine)) {
    if (line === "container" || line === "") continue;
    assert.ok(
      ours.has(line),
      `missing reference element ${line} in:\n${state}`,
    );
  }
  assert.equal(state.split("\n")[0], reference.split("\n")[0]);
  assert.ok(state.split("\n").length <= reference.split("\n").length);
}

/**
 * One request to the reference desktop helper.
 * @param {{ stdin: import("node:stream").Writable }} helper
 * @param {AsyncIterator<string>} lines
 * @param {object} request
 */
async function askReference(helper, lines, request) {
  helper.stdin.write(JSON.stringify(request) + "\n");
  const line = await lines.next();
  return JSON.parse(String(line.value));
}

/**
 * Compare the tree and the app list with the reference helper, if installed.
 * @param {Js} js
 * @param {string} state
 */
async function compareWithReference(js, state) {
  const referenceRoot =
    process.env["CUA_REFERENCE_ROOT"] ?? "/usr/lib/chatgpt/resources/cua_node";
  const helperPath = `${referenceRoot}/lib/node_modules/@oai/sky/bin/linux/sky_linux_x64`;
  if (!existsSync(helperPath)) return;
  const helper = spawn(helperPath, ["server"], {
    stdio: ["pipe", "pipe", "ignore"],
  });
  const lines = createInterface({ input: helper.stdout })[
    Symbol.asyncIterator
  ]();
  try {
    const metadata = JSON.parse(
      output(await js("nodeRepl.write(JSON.stringify(window));")),
    );
    const response = await askReference(helper, lines, {
      id: 1,
      command: "get_window_state",
      input: { window: metadata, include_screenshot: false },
    });
    assert.equal(response.ok, true);
    const moduleRoot = `${referenceRoot}/lib/node_modules/@oai/sky/dist/project/cua/sky_js/src/targets/linux`;
    const { accessibility_tree } = await import(
      `${moduleRoot}/accessibility_tree.js`
    );
    const { ElementIds } = await import(`${moduleRoot}/element_ids.js`);
    new ElementIds().assign(response.output.ax_tree, metadata, false);
    assertCoversReference(
      state,
      `Accessibility source: ${response.output.ax_tree_source}\n${accessibility_tree(response.output.ax_tree).to_string()}`,
    );
    const listed = await askReference(helper, lines, {
      id: 2,
      command: "list_apps",
      input: {},
    });
    await compareApps(js, listed.output);
  } finally {
    helper.kill();
    await lines.return?.();
  }
}

/**
 * OpenCuria lists the same apps as the reference and adds which window a
 * dialog belongs to (transient_for).
 * @param {Js} js
 * @param {{ id: string; name: string; windows: object[] }[]} referenceApps
 */
async function compareApps(js, referenceApps) {
  const apps = referenceApps.map((app) => ({
    id: app.id,
    displayName: app.name,
    isRunning: app.windows.length > 0,
    windows: app.windows,
  }));
  /** @type {{ windows: Record<string, unknown>[] }[]} */
  const ourApps = JSON.parse(
    output(
      await js(
        "nodeRepl.write(JSON.stringify(await cua.listApps({emit:false})));",
      ),
    ),
  );
  assert.deepEqual(
    ourApps.map((app) => ({
      ...app,
      windows: app.windows.map((window) =>
        Object.fromEntries(
          Object.entries(window).filter(([key]) => key !== "transient_for"),
        ),
      ),
    })),
    apps,
  );
}

/**
 * The element ID on the first line of a state that matches a pattern.
 * @param {string} state
 * @param {RegExp} pattern
 */
function elementId(state, pattern) {
  const id = pattern.exec(state)?.[1];
  assert.ok(id, `${String(pattern)} in:\n${state}`);
  return Number(id);
}

/**
 * Typing by element and coordinates, the clipboard and Unicode.
 * @param {Js} js
 * @param {string} state
 * @param {string} resultFile
 */
async function checkTyping(js, state, resultFile) {
  const entry = elementId(state, /(\d+) text .*Verification text/);
  const button = elementId(state, /(\d+) push button Save verification/);
  const saved = () => readFile(resultFile, "utf8");
  await js(
    `await app.typeText('Semantik äöü', ${String(entry)}); await app.click(${String(button)});`,
  );
  assert.equal(await saved(), "Semantik äöü");
  await js(
    `await app.click(${String(entry)}).catch(()=>{}); await app.pressKey('Control_L+a'); await app.typeText('Clipboard ✅ äöü'); await app.click(${String(button)});`,
  );
  assert.equal(await saved(), "Clipboard ✅ äöü");
  // A real click on the button moved the focus there: select the entry's text first.
  await js(
    `await app.focus(${String(entry)}); await app.pressKey('Control_L+a'); await app.typeText('Semantic replacement äöü', ${String(entry)}); await app.click(${String(button)});`,
  );
  assert.equal(await saved(), "Semantic replacement äöü");
  await js(
    `await app.focus(${String(entry)}); await app.pressKey('Control_L+a'); await app.typeText('Coordinates correct', ${String(entry)}); await app.getScreenshot({emit:false}); await app.click([300,90]);`,
  );
  assert.equal(await saved(), "Coordinates correct");
}

/** @param {Js} js */
async function checkScreenshot(js) {
  await js("await app.click([300,90]);");
  const screenshot = await js("await app.getAXStateAndScreenshot();");
  const images = imageBlocks(screenshot);
  assert.equal(images.length, 1);
  assert.match(output(screenshot), /Saved: Coordinates correct/);
  const target = process.env["CUA_TEST_SCREENSHOT"];
  const [image] = images;
  if (target && image)
    await writeFile(target, Buffer.from(image.data, "base64"));
}

test(
  "real GTK desktop: AX, Unicode typing, clipboard, screenshots, and stale bindings",
  { skip: !DESKTOP },
  async (t) => {
    const { client, js, title, resultFile } = await startFixture(t);
    const state = await bindFixture(js, title);
    await compareWithReference(js, state);
    await checkTyping(js, state, resultFile);
    await checkScreenshot(js);
    await js(
      "var old = app; var app = await cua.getApp({windowId:window.id});",
    );
    assert.match(
      output(await js("await old.getAXState();")),
      /Accessibility source: at_spi/,
    );
    await client.callTool({ name: "js_reset", arguments: {} });
    assert.match(output(await js("nodeRepl.write(typeof app);")), /undefined/);
  },
);
