import { test } from "vitest";
import assert from "node:assert/strict";
import {
  callMethod,
  fakeDesktop,
  loadCreateCua,
  treeNode as node,
} from "./testUtils.mjs";

const createCua = await loadCreateCua();

/**
 * The agent API over a fake desktop.
 * @param {Parameters<typeof fakeDesktop>[0]} [options]
 */
function fake(options) {
  const desktop = fakeDesktop(options);
  return {
    ...desktop,
    cua: createCua(desktop.native, desktop.write, desktop.emitImage),
  };
}

test("getApp finds windows by name, explains ambiguity and launches installed apps", async () => {
  const one = fake();
  const app = await one.cua.getApp("chrome", { emit: false });
  assert.equal(app.windowId, 5);
  assert.equal(one.printed(), "");
  const two = fake({
    windows: [
      { id: 5, app: "Chrome", title: "A" },
      { id: 6, app: "Chrome", title: "B" },
    ],
  });
  await assert.rejects(
    two.cua.getApp("Chrome"),
    /Several windows match "Chrome"[\s\S]*5 Chrome “A”[\s\S]*6 Chrome “B”/,
  );
  assert.equal(
    (await two.cua.getApp({ title: "B" }, { emit: false })).windowId,
    6,
  );
  const launch = fake({
    windows: [],
    apps: [{ id: "org.xfce.mousepad.desktop", displayName: "Mousepad" }],
  });
  const editor = await launch.cua.getApp("Mousepad", { emit: false });
  assert.equal(editor.windowId, 9);
  assert.ok(
    launch.calls.some(
      ([op, args]) =>
        op === "launch_app" && args["app"] === "org.xfce.mousepad.desktop",
    ),
  );
  // A title names an existing window: no launch could produce it.
  const titled = fake({
    windows: [],
    apps: [{ id: "org.xfce.mousepad.desktop", displayName: "Mousepad" }],
  });
  await assert.rejects(
    titled.cua.getApp({ app: "Mousepad", title: /Notes/ }),
    /No open window matches/,
  );
  assert.ok(!titled.calls.some(([op]) => op === "launch_app"));
  await assert.rejects(
    fake({ windows: [] }).cua.getApp("Nothing"),
    /No open window matches "Nothing"/,
  );
  const own = fake({
    windows: [{ id: 7, app: "Xfce4-terminal", title: "Terminal - root" }],
    apps: [
      {
        id: "xfce4-terminal.desktop",
        displayName: "Xfce Terminal",
        windows: [
          { id: 7, app: "xfce4-terminal.desktop", title: "Terminal - root" },
        ],
      },
    ],
  });
  assert.equal(
    (await own.cua.getApp("Xfce Terminal", { emit: false })).windowId,
    7,
  );
  assert.ok(!own.calls.some(([op]) => op === "launch_app"));
  const several = fake({
    windows: [],
    apps: [
      { id: "a.desktop", displayName: "Xfce Terminal" },
      { id: "b.desktop", displayName: "Terminal Emulator" },
    ],
  });
  await assert.rejects(
    several.cua.getApp("Terminal"),
    /Several installed apps match "Terminal"[\s\S]*Xfce Terminal \(a\.desktop\)/,
  );
});

test("menus and popovers do not make an app name ambiguous", async () => {
  const { cua } = fake({
    windows: [
      { id: 5, app: "gnome-calculator", title: "Calculator" },
      {
        id: 6,
        app: "gnome-calculator",
        title: "gnome-calculator",
        window_type: "menu",
      },
    ],
  });
  assert.equal((await cua.getApp("Calculator", { emit: false })).windowId, 5);
});

test("query fields agent code passes unchecked keep their meaning", async () => {
  const { cua, arg, state } = fake({
    windows: [
      { id: 5, app: "gnome-calculator", title: "Calculator" },
      { id: 6, app: "gedit", title: "notes 2024.txt" },
    ],
    nodes: [
      node(1, "frame Calculator", { depth: 0, name: "Calculator" }),
      node(2, "push button 5", { parent: 1, actions: ["press"] }),
      node(3, "push button 6", {
        parent: 1,
        actions: ["press"],
        states: ["enabled", "focused"],
      }),
    ],
  });
  // Numbers match as their text: a calculator's keys, a year in a title.
  const notes = await callMethod(cua, "getApp", [{ title: 2024 }, {}]);
  assert.equal(Reflect.get(Object(notes), "windowId"), 6);
  const app = await cua.getApp("Calculator", { emit: false });
  await callMethod(app, "click", [{ role: "button", name: 5 }]);
  assert.equal(arg("elementId"), 2);
  // Any iterable lists states; a truthy `gone` waits for disappearance.
  await callMethod(app, "click", [{ states: new Set(["focused"]) }]);
  assert.equal(arg("elementId"), 3);
  state.onRead = (current) => {
    current.nodes = current.nodes.filter((item) => item.id !== 3);
  };
  const gone = callMethod(app, "waitFor", [{ name: 6 }, { gone: 1 }]);
  assert.equal(await gone, undefined);
});

test("rewriteDocumentation reports a failed write as a rejection", async () => {
  const cua = createCua(
    async () => ({}),
    () => {
      throw new Error("No active JavaScript execution");
    },
    async () => undefined,
  );
  const call = cua.rewriteDocumentation();
  assert.ok(call instanceof Promise);
  await assert.rejects(call, /No active JavaScript execution/);
});

test("the inventory calls print their items once documented and return them", async () => {
  const desktop = fake({
    windows: [{ id: 5, app: "gedit", title: "notes.txt" }],
    apps: [
      {
        id: "org.gnome.gedit.desktop",
        displayName: "Text Editor",
        windows: [{ id: 5, app: "gedit", title: "notes.txt" }],
      },
      { id: "firefox.desktop", displayName: "Firefox" },
    ],
  });
  const windows = await desktop.cua.listWindows();
  assert.deepEqual(windows, desktop.state.windows);
  const apps = await desktop.cua.listApps();
  assert.equal(Array.isArray(apps) ? apps.length : 0, 2);
  assert.deepEqual(await desktop.cua.getState({ emit: false }), {});
  // The documentation comes first and once; each listing is one state block.
  assert.deepEqual(
    desktop.writes.map(([name]) => name),
    ["cua.core", "cua.state", "cua.state"],
  );
  assert.deepEqual(desktop.writes.slice(1), [
    ["cua.state", "5 gedit “notes.txt”"],
    ["cua.state", "Text Editor (org.gnome.gedit) — open: 5\nFirefox (firefox)"],
  ]);
});

test("the inventory prints the raw reply and an empty listing as (none)", async () => {
  const empty = fake({ windows: [] });
  assert.deepEqual(await empty.cua.listWindows(), []);
  assert.equal(empty.last(), "(none)");
  const raw = fake();
  assert.deepEqual(await raw.cua.getState(), {});
  assert.equal(raw.last(), "{}");
});

test("waitForWindow takes the focused or newest match and says how many matched", async () => {
  const desktop = fake({
    windows: [
      { id: 5, app: "Chrome", title: "A" },
      { id: 7, app: "Chrome", title: "B" },
    ],
  });
  const newest = await desktop.cua.waitForWindow({ app: "Chrome" });
  assert.equal(newest.id, 7);
  assert.equal(
    desktop.last(),
    "7 Chrome “B” (of 2 matching windows: focused or newest)",
  );
  desktop.state.windows = [
    { id: 5, app: "Chrome", title: "A", focused: true },
    { id: 7, app: "Chrome", title: "B" },
  ];
  const writes = desktop.writes.length;
  const focused = await desktop.cua.waitForWindow("Chrome", { emit: false });
  assert.equal(focused.id, 5);
  assert.equal(desktop.writes.length, writes);
});

test("waitForWindow polls until a launched window appears, else names the query", async () => {
  const desktop = fake({ windows: [] });
  const waiting = desktop.cua.waitForWindow(
    { app: "Mousepad" },
    { timeoutMs: 5000 },
  );
  await desktop.cua.computer.launch_app({ app: "mousepad" });
  assert.deepEqual(
    desktop.calls.find(([op]) => op === "launch_app"),
    ["launch_app", { app: "mousepad" }],
  );
  assert.equal((await waiting).id, 9);
  assert.equal(desktop.last(), "9 Mousepad “Untitled - Mousepad”");
  await assert.rejects(
    desktop.cua.waitForWindow({ title: "Report" }, { timeoutMs: 0 }),
    /^Error: No window matching \{title:"Report"\} appeared within 0 ms\.$/,
  );
});

test("rewriteDocumentation writes it again only for another request", async () => {
  const desktop = fakeDesktop();
  /** @type {unknown} */
  let request = "first";
  const cua = createCua(
    desktop.native,
    desktop.write,
    desktop.emitImage,
    () => request,
  );
  const documented = () =>
    desktop.writes.filter(([name]) => name === "cua.core").length;
  await cua.rewriteDocumentation();
  assert.equal(documented(), 1);
  await cua.rewriteDocumentation();
  await cua.listWindows({ emit: false });
  assert.equal(documented(), 1);
  request = "second";
  await cua.rewriteDocumentation();
  assert.equal(documented(), 2);
  // A call without request metadata cannot be told apart: write it again.
  request = undefined;
  await cua.rewriteDocumentation();
  await cua.rewriteDocumentation();
  assert.equal(documented(), 4);
});
