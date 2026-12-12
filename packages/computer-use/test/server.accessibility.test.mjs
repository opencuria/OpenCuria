import { onTestFinished, test } from "vitest";
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath, pathToFileURL } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import {
  DESKTOP,
  NEEDS_DESKTOP,
  SERVER,
  definedEnvironment,
  desktopEnvironment,
  hasPyQt,
  imageBlocks,
  output,
} from "./testUtils.mjs";

/** @typedef {NodeJS.ProcessEnv} Environment */
/** @typedef {(code: string) => Promise<unknown>} Js */
/** @typedef {{ id: number; title?: string }} ListedWindow */

const FIELD =
  /(\d+) (?:entry|text) \([^\n)]*settable[^\n)]*\) Verification text/;
const SAVE = /(\d+) push button Save verification/;
const delay = () => sleep(100);

/**
 * @param {string} directory
 * @returns {Promise<void>}
 */
const removeDirectory = (directory) =>
  rm(directory, {
    recursive: true,
    force: true,
    maxRetries: 10,
    retryDelay: 100,
  });

/**
 * @param {Environment} environment
 * @param {string} title
 */
async function connect(environment, title) {
  const client = new Client({
    name: "accessibility-desktop-regression",
    version: "1",
  });
  await client.connect(
    new StdioClientTransport({
      command: process.env["CUA_TEST_NODE"] ?? process.execPath,
      args: [process.env["CUA_TEST_SERVER"] ?? SERVER],
      env: definedEnvironment({
        DISPLAY: environment["DISPLAY"],
        XAUTHORITY: environment["XAUTHORITY"] ?? "/root/.Xauthority",
        DBUS_SESSION_BUS_ADDRESS: environment["DBUS_SESSION_BUS_ADDRESS"],
        OPENCURIA_CUA_SESSION_ID: title,
        OPENCURIA_CUA_TURN_ID: title,
      }),
      stderr: "pipe",
    }),
  );
  const initial = await client.callTool({
    name: "js",
    arguments: { code: "await cua.listWindows({emit:false});" },
  });
  assert.equal(!!initial.isError, false, output(initial));
  /** @type {Js} */
  async function js(code) {
    const result = await client.callTool({ name: "js", arguments: { code } });
    assert.equal(!!result.isError, false, output(result));
    return result;
  }
  return { client, js };
}

/**
 * The element ID the first match of a pattern names.
 * @param {string} state
 * @param {RegExp} pattern
 */
function elementId(state, pattern) {
  const id = pattern.exec(state)?.[1];
  assert.ok(id, `${String(pattern)} in:\n${state}`);
  return Number(id);
}

/**
 * @param {Js} js
 * @returns {Promise<ListedWindow[]>}
 */
async function listWindows(js) {
  return JSON.parse(
    output(
      await js(
        "nodeRepl.write(JSON.stringify(await cua.listWindows({emit:false})));",
      ),
    ),
  );
}

/** @param {Js} js */
async function readState(js) {
  return output(
    await js("nodeRepl.write(await app.getAXState({emit:false}));"),
  );
}

/**
 * Wait for exactly one window with the title and bind it as `app`.
 * @param {Js} js
 * @param {string} title
 */
async function bindTitled(js, title) {
  /** @param {ListedWindow} window */
  const titled = (window) => window.title?.includes(title) === true;
  let inventory = await listWindows(js);
  for (let tries = 1; tries < 100 && !inventory.some(titled); tries++) {
    await delay();
    inventory = await listWindows(js);
  }
  const matching = inventory.filter(titled);
  assert.equal(
    matching.length,
    1,
    `Expected exactly one fixture window: ${JSON.stringify(inventory)}`,
  );
  return output(
    await js(
      `var app = await cua.getApp({windowId:${String(matching[0]?.id)}});`,
    ),
  );
}

/**
 * Bind the fixture window and wait until its form is in the tree.
 * @param {Js} js
 * @param {string} title
 */
async function bindWindow(js, title) {
  const initial = await bindTitled(js, title);
  assert.match(
    initial,
    FIELD,
    "The initial getApp observation must expose the editable field",
  );
  assert.match(initial, SAVE);
  let state = await readState(js);
  for (
    let tries = 1;
    tries < 50 && !(FIELD.test(state) && SAVE.test(state));
    tries++
  ) {
    await delay();
    state = await readState(js);
  }
  assert.match(state, /Accessibility source: at_spi/);
  assert.match(state, FIELD);
  assert.match(state, SAVE);
  return state;
}

/**
 * Type into the form's field by its ID and save with the button.
 * @param {Js} js
 * @param {string} state
 * @param {string} value
 */
async function saveByAccessibility(js, state, value) {
  const entry = elementId(state, FIELD);
  await js(
    `await app.typeText(${JSON.stringify(value)},${String(entry)}); await app.typeText(' fertig',${String(entry)});`,
  );
  const expected = `Saved: ${value} fertig`;
  // Re-read after editing: never carry an element ID across an observation.
  const button = elementId(await readState(js), SAVE);
  await js(`await app.click(${String(button)});`);
  let saved = await readState(js);
  for (let tries = 1; tries < 30 && !saved.includes(expected); tries++) {
    await delay();
    saved = await readState(js);
  }
  assert.ok(saved.includes(expected), saved);
  return saved;
}

/**
 * Whether a window with the title became visible.
 * @param {Environment} environment
 * @param {string} title
 */
async function waitVisible(environment, title) {
  for (let tries = 0; tries < 100; tries++) {
    try {
      execFileSync(
        "/usr/bin/xdotool",
        ["search", "--onlyvisible", "--name", title],
        { env: environment, stdio: "ignore" },
      );
      return true;
    } catch {
      // Not visible yet.
    }
    await delay();
  }
  return false;
}

/** @param {number} processId */
function terminateGroup(processId) {
  try {
    process.kill(-processId, "SIGTERM");
  } catch {
    // The browser already ended.
  }
}

/**
 * Write a screenshot and the accessibility text next to it, when requested.
 * @param {Js} js
 * @param {string | undefined} target
 * @param {string} state
 */
async function saveScreenshot(js, target, state) {
  if (!target) return;
  const [image] = imageBlocks(await js("await app.getAXStateAndScreenshot();"));
  assert.ok(image);
  await writeFile(`${target}.ax.txt`, state);
  await writeFile(target, Buffer.from(image.data, "base64"));
}

/**
 * Write a Chrome test page with a field, a button and a result line.
 * @param {string} page
 * @param {string} title
 */
async function writePage(page, title) {
  await writeFile(
    page,
    `<!doctype html><title>${title}</title><body><h1>${title}</h1><label>Verification text<input aria-label="Verification text" id="entry"></label><button onclick="document.getElementById('result').textContent='Saved: '+document.getElementById('entry').value">Save verification</button><p id="result">Not saved</p>`,
  );
}

/**
 * Let the agent launch Chrome through a desktop entry, as an installed app.
 * @param {Js} js
 * @param {{ directory: string; chrome: string; args: string[]; title: string }} launch
 */
async function launchByAgent(js, { directory, chrome, args, title }) {
  const launcher = `${directory}/launch-chrome`;
  await writeFile(
    launcher,
    `#!/bin/sh\necho $$ > '${directory}/agent.pid'\nexec '${chrome}' ${args.map((arg) => `'${arg.replaceAll("'", "'\\''")}'`).join(" ")}\n`,
    { mode: 0o755 },
  );
  const desktop = `${directory}/chrome.desktop`;
  await writeFile(
    desktop,
    `[Desktop Entry]\nType=Application\nName=${title}\nExec=/usr/bin/setsid ${launcher}\nTerminal=false\n`,
  );
  await js(`await cua.computer.launch_app({app:${JSON.stringify(desktop)}});`);
}

/**
 * The process group of the agent-launched browser, if it started.
 * @param {string} directory
 */
async function agentProcessId(directory) {
  try {
    return Number(await readFile(`${directory}/agent.pid`, "utf8"));
  } catch {
    return undefined; // The launcher never ran.
  }
}

/**
 * One Chrome mode: a browser the user opened before the agent, or one the
 * agent launched.
 * @param {{ mode: "manual" | "agent"; directory: string; chrome: string; environment: Environment }} run
 */
async function chromeMode({ mode, directory, chrome, environment }) {
  const title = `OpenCuria AX ${mode} ${String(process.pid)}`;
  const page = `${directory}/${mode}.html`;
  await writePage(page, title);
  const args = [
    "--no-sandbox",
    "--no-first-run",
    "--disable-dev-shm-usage",
    `--user-data-dir=${directory}/${mode}-profile`,
    "--new-window",
    pathToFileURL(page).href,
  ];
  /** @type {number | undefined} */
  let processId;
  /** @type {Client | undefined} */
  let client;
  onTestFinished(async () => {
    if (client) await client.close();
    processId ??= await agentProcessId(directory);
    if (processId) terminateGroup(processId);
  });
  if (mode === "manual") {
    // Start before the MCP client: this is the user's already-open browser.
    const child = spawn(chrome, args, {
      env: environment,
      detached: true,
      stdio: "ignore",
    });
    processId = child.pid;
    assert.ok(
      await waitVisible(environment, title),
      "The manual browser must be visible before the MCP client starts",
    );
  }
  const connection = await connect(environment, title);
  client = connection.client;
  const { js } = connection;
  if (mode === "agent")
    await launchByAgent(js, { directory, chrome, args, title });
  const state = await bindWindow(js, title);
  const saved = await saveByAccessibility(js, state, `${mode} äöü ✅ 🧪`);
  if (mode === "manual")
    await saveScreenshot(js, process.env["CUA_TEST_CHROME_SCREENSHOT"], saved);
}

/** @type {[mode: "manual" | "agent", window: string][]} */
const CHROME_MODES = [
  ["manual", "a manually opened window exposes"],
  ["agent", "an agent-launched window exposes"],
];
for (const [mode, window] of CHROME_MODES) {
  test(
    `real Chrome: ${window} working web AX controls without CDP or force flags`,
    { timeout: 90000 },
    async (context) => {
      context.skip(!DESKTOP, NEEDS_DESKTOP);
      const directory = await mkdtemp(`${tmpdir()}/opencuria-ax-chrome-`);
      const environment = await desktopEnvironment();
      const chrome =
        process.env["CUA_TEST_CHROME"] ?? "/usr/bin/google-chrome-stable";
      onTestFinished(() => removeDirectory(directory));
      await chromeMode({ mode, directory, chrome, environment });
    },
  );
}

test(
  "real Qt: pre-existing native window exposes actionable AX controls",
  { timeout: 45000 },
  async (context) => {
    context.skip(!DESKTOP, NEEDS_DESKTOP);
    if (!hasPyQt())
      context.skip(
        "Install python3-pyqt5 to verify the Qt accessibility bridge",
      );
    const directory = await mkdtemp(`${tmpdir()}/opencuria-ax-qt-`);
    const environment = await desktopEnvironment();
    const title = `OpenCuria Qt AX ${String(process.pid)}`;
    const resultFile = `${directory}/saved.txt`;
    const fixture = spawn(
      "/usr/bin/python3",
      [fileURLToPath(new URL("./fixtures/qt.py", import.meta.url))],
      {
        env: {
          ...environment,
          CUA_TEST_TITLE: title,
          CUA_TEST_RESULT: resultFile,
        },
        stdio: "ignore",
      },
    );
    const { client, js } = await connect(environment, title);
    onTestFinished(async () => {
      await client.close();
      fixture.kill();
      await removeDirectory(directory);
    });
    const state = await bindWindow(js, title);
    await saveByAccessibility(js, state, "Qt äöü ✅ 🧪");
    assert.equal(await readFile(resultFile, "utf8"), "Qt äöü ✅ 🧪 fertig");
  },
);

/**
 * Close a window by its X id.
 * @param {Environment} environment
 * @param {number} windowId
 */
function closeWindow(environment, windowId) {
  try {
    execFileSync("/usr/bin/xdotool", ["windowclose", String(windowId)], {
      env: environment,
      stdio: "ignore",
    });
  } catch {
    // The window is already closed.
  }
}

/**
 * Thunar's icon view does not expose its items through AT-SPI. Its standard
 * list view does, and the view switch itself is a semantic button action.
 * Returns the state that shows the folder.
 * @param {Js} js
 * @param {string} state
 */
async function showFolderAsList(js, state) {
  await js(
    `await app.click(${String(elementId(state, /(\d+) push button List View/))});`,
  );
  const folder = /(\d+) (?:icon|table cell) (?:\([^\n)]*\) )?Semantic folder/;
  let current = await readState(js);
  for (let tries = 1; tries < 30 && !folder.test(current); tries++) {
    await delay();
    current = await readState(js);
  }
  await js(
    `await app.click(${String(elementId(current, folder))}); await app.pressKey('Return');`,
  );
}

test(
  "real Thunar: attach to an existing file manager and open a folder by AX index",
  { timeout: 45000 },
  async (context) => {
    context.skip(!DESKTOP, NEEDS_DESKTOP);
    const directory = await mkdtemp(`${tmpdir()}/opencuria-ax-thunar-`);
    await mkdir(`${directory}/Semantic folder`);
    const environment = await desktopEnvironment();
    const title = directory.slice(directory.lastIndexOf("/") + 1);
    /** @type {number | undefined} */
    let windowId;
    /** @type {Client | undefined} */
    let client;
    const fixture = spawn("/usr/bin/thunar", [directory], {
      env: environment,
      stdio: "ignore",
    });
    onTestFinished(async () => {
      if (client) await client.close();
      if (windowId) closeWindow(environment, windowId);
      fixture.kill();
      await removeDirectory(directory);
    });
    assert.ok(
      await waitVisible(environment, title),
      "Thunar must be visible before the MCP client starts",
    );
    const connection = await connect(environment, title);
    client = connection.client;
    const { js } = connection;
    const windows = await listWindows(js);
    const window = windows.find((value) => value.title?.includes(title));
    assert.ok(window, JSON.stringify(windows));
    windowId = window.id;
    let state = output(
      await js(`var app = await cua.getApp({windowId:${String(windowId)}});`),
    );
    assert.match(state, /Accessibility source: at_spi/);
    assert.match(state, /menu bar/);
    await showFolderAsList(js, state);
    state = await readState(js);
    assert.match(state, /Semantic folder.*(?:Thunar|File Manager)/);
    await saveScreenshot(js, process.env["CUA_TEST_THUNAR_SCREENSHOT"], state);
    const iconView = /(\d+) push button Icon View/.exec(state)?.[1];
    if (iconView) await js(`await app.click(${iconView});`);
  },
);
