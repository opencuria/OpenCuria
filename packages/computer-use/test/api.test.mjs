import { test } from "node:test";
import assert from "node:assert/strict";
import { callMethod, loadCreateCua } from "./testUtils.mjs";

const createCua = await loadCreateCua();

/** @typedef {{ id: number; app: string; title: string; window_type?: string }} Window */
/** @typedef {{ id: string; displayName: string; windows?: Window[] }} App */
/** @typedef {ReturnType<typeof node>} Node */
/** @typedef {Record<string, unknown>} Args */
/**
 * @typedef {object} FakeState
 * @property {Window[]} windows
 * @property {Node[]} nodes
 * @property {number} reads
 * @property {[string, string][]} failures
 * @property {((state: FakeState) => void) | undefined} onRead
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
 * @param {number} id
 * @param {string} line
 * @param {{ role?: string; name?: string; parent?: number; depth?: number; value?: string; context?: string; states?: string[]; actions?: string[] }} [extra]
 */
const node = (id, line, extra = {}) => {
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
 * @param {App[]} apps
 * @returns {Map<string, (args: Args) => Args>}
 */
function fakeReplies(state, apps) {
  /** @type {[string, (args: Args) => Args][]} */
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
        const result = { source: "at_spi", nodes: state.nodes };
        if (args["image"])
          Object.assign(result, {
            image: Buffer.from([1, 2]).toString("base64"),
            width: 2,
            height: 1,
            scale: 1,
            region: null,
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
  ];
  return new Map(entries);
}

/** @param {{ windows?: Window[]; apps?: App[]; nodes?: Node[] }} [options] */
function fake({
  windows = [{ id: 5, app: "Chrome", title: "Form - Chrome" }],
  apps = [],
  nodes,
} = {}) {
  /** @type {[string, Args][]} */
  const calls = [];
  /** @type {string[]} */
  const output = [];
  /** @type {FakeState} */
  const state = {
    windows,
    nodes: nodes ?? [
      node(1, "frame Form", { depth: 0, name: "Form" }),
      node(2, "text Keywords", { parent: 1, role: "static", name: "Keywords" }),
      node(3, "entry (settable) Keywords", {
        parent: 1,
        states: ["enabled", "editable", "settable", "focusable"],
      }),
      node(4, "push button Save", { parent: 1, actions: ["press"] }),
      node(5, "push button Save draft", { parent: 1, actions: ["press"] }),
    ],
    reads: 0,
    failures: [],
    onRead: undefined,
  };
  const replies = fakeReplies(state, apps);
  /**
   * @param {string} op
   * @param {Args} [args]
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
  const cua = createCua(
    native,
    (value) => {
      output.push(String(value));
    },
    async () => {
      output.push("[image]");
    },
  );
  return {
    cua,
    calls,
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

test("queries resolve to operable controls, prefer exact names and report ambiguity", async () => {
  const { cua, calls, arg } = fake();
  const app = await cua.getApp("Chrome", { emit: false });
  await app.setValue({ name: "Keywords" }, "äöü");
  assert.deepEqual(calls.at(-1), [
    "set_value",
    { windowId: 5, identity: "bound-5", elementId: 3, value: "äöü" },
  ]);
  await app.click({ role: "button", name: "Save" });
  assert.equal(arg("elementId"), 4);
  await app.click({ role: "button", name: "save", index: 1 });
  assert.equal(arg("elementId"), 5);
  await app.click("Save draft");
  assert.equal(arg("elementId"), 5);
  await assert.rejects(
    app.click({ role: "button" }),
    /2 elements match \{role:"button"\}[\s\S]*4 push button Save/,
  );
  await assert.rejects(
    app.click({ name: "Missing" }, { timeoutMs: 0 }),
    /No element matches \{name:"Missing"\} after 0 ms/,
  );
  await app.click([10, 20], { key: "shift" });
  assert.deepEqual(arg("coordinates"), [10, 20]);
  // A RegExp role also covers the toolkit roles behind common names.
  await app.setValue({ role: /textbox|search/, name: "Keywords" }, "x");
  assert.equal(arg("elementId"), 3);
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

test("of several matches the exact, operable one with content wins", async () => {
  const { cua, arg } = fake({
    nodes: [
      node(1, "frame Writer", { depth: 0, name: "Writer" }),
      node(2, "menu Formatting Mark", {
        parent: 1,
        role: "menu",
        name: "Formatting Mark",
      }),
      node(3, "menu item Hyphen", { parent: 2 }),
      node(4, "menu Format", { parent: 1, role: "menu", name: "Format" }),
      node(5, "menu item Text", { parent: 4 }),
      node(6, "menu Format", { parent: 1, role: "menu", name: "Format" }),
    ],
  });
  const app = await cua.getApp("Chrome", { emit: false });
  await app.click({ role: "menu", name: "Format" });
  assert.equal(arg("elementId"), 4);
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

test("an app bound by name follows a replaced window", async () => {
  const { cua, state, output, arg } = fake();
  const app = await cua.getApp("Chrome", { emit: false });
  state.windows = [{ id: 8, app: "Chrome", title: "Form - Chrome" }];
  state.failures.push([
    "click",
    "Bind this window again from a fresh inventory",
  ]);
  await app.click({ role: "button", name: "Save" });
  assert.equal(app.windowId, 8);
  assert.equal(arg("windowId"), 8);
  assert.match(output.join(""), /window was replaced; now bound to 8 Chrome/);
  const fixed = await fake().cua.getApp({ windowId: 5 }, { emit: false });
  assert.equal(fixed.windowId, 5);
});

test("a stale query target is resolved again once", async () => {
  const { cua, calls, state } = fake();
  const app = await cua.getApp("Chrome", { emit: false });
  state.failures.push([
    "click",
    "Element 4 (push button 'Save') no longer exists; find it again",
  ]);
  await app.click({ role: "button", name: "Save" });
  assert.equal(calls.filter(([op]) => op === "click").length, 2);
});

test("getAXState prints changes after the first full tree, and everything on request", async () => {
  const filler = Array.from({ length: 40 }, (_, index) =>
    node(100 + index, `text Paragraph ${index}`, { parent: 1, role: "static" }),
  );
  const { cua, state, last } = fake();
  state.nodes = [...state.nodes, ...filler];
  const app = await cua.getApp("Chrome");
  assert.match(
    last(),
    /^Accessibility source: at_spi\n1 frame Form\n\t2 text Keywords/,
  );
  const [frame, keywords, , save] = state.nodes;
  assert.ok(frame && keywords && save);
  state.nodes = [
    frame,
    keywords,
    node(3, "entry (settable) Keywords, Value: neu", {
      parent: 1,
      value: "neu",
      states: ["editable"],
    }),
    save,
    node(6, "dialog Content Rights", { parent: 1 }),
    node(7, "push button Done", { parent: 6, depth: 2 }),
    ...filler,
  ];
  const full = await app.getAXState();
  assert.match(full, /^Accessibility source: at_spi\n1 frame Form/);
  const printed = last();
  assert.match(printed, /changes since the previous state/);
  assert.match(printed, /~ 3 entry \(settable\) Keywords, Value: neu/);
  assert.match(
    printed,
    /\+ 6 dialog Content Rights \(in 1\)\n\t\+ 7 push button Done/,
  );
  assert.match(printed, /- 5 push button Save draft/);
  await app.getAXState();
  assert.match(last(), /No changes since the previous state/);
  await app.getAXState({ disableDiffing: true });
  assert.match(last(), /^Accessibility source: at_spi\n1 frame Form/);
});

test("large trees are cut at a line with a notice; return values stay complete", async () => {
  const nodes = [node(1, "frame Big", { depth: 0 })];
  for (let id = 2; id < 3000; id++)
    nodes.push(
      node(id, `text Row ${id} ${"x".repeat(20)}`, {
        parent: 1,
        role: "static",
      }),
    );
  const { cua, last } = fake({ nodes });
  const app = await cua.getApp("Chrome", { emit: false });
  const full = await app.getAXState();
  assert.equal(full.split("\n").length, 3000);
  assert.ok(Buffer.byteLength(last()) <= 32 * 1024 + 1);
  assert.match(last(), /\[Showing \d+ of 2999 lines \(output limit\)/);
});

test("find prints only matches; waitFor waits for appearance and disappearance", async () => {
  const { cua, state, last } = fake();
  const app = await cua.getApp("Chrome", { emit: false });
  const found = await app.find({ role: "button" });
  assert.deepEqual(
    found.map((item) => item.id),
    [4, 5],
  );
  assert.equal(last(), "4 push button Save\n5 push button Save draft");
  assert.deepEqual(await app.find("nothing"), []);
  assert.match(last(), /No element matches "nothing"/);
  state.onRead = (current) => {
    if (current.reads === 4)
      current.nodes = [
        ...current.nodes,
        node(8, "text Saved", { parent: 1, role: "static" }),
      ];
  };
  const saved = await app.waitFor("Saved", { timeoutMs: 3000 });
  assert.equal(saved?.id, 8);
  state.onRead = (current) => {
    current.nodes = current.nodes.filter((item) => item.id !== 8);
  };
  assert.equal(
    await app.waitFor("Saved", { gone: true, timeoutMs: 3000 }),
    undefined,
  );
  assert.match(last(), /Gone: "Saved"/);
  state.onRead = undefined;
  await assert.rejects(
    app.waitFor("Never", { timeoutMs: 300 }),
    /waitFor timed out after 300 ms/,
  );
});

test("waitFor re-reads the whole tree about once per second for toolkits without events", async () => {
  const { cua, calls } = fake();
  const app = await cua.getApp("Chrome", { emit: false });
  await assert.rejects(app.waitFor("Never", { timeoutMs: 1300 }));
  assert.ok(
    calls.some(([op, args]) => op === "state" && args["fresh"] === true),
  );
});

test("files, screenshots and bounds pass their targets to the driver", async () => {
  const { cua, arg, last } = fake();
  const app = await cua.getApp("Chrome", { emit: false });
  assert.deepEqual(
    await app.chooseFiles(["/a.png", "/b.png"], {
      trigger: { role: "button", name: "Save" },
    }),
    { files: ["/a.png", "/b.png"], dialog: "Open Files" },
  );
  assert.equal(arg("triggerElementId"), 4);
  assert.match(last(), /Chose 2 file\(s\) in “Open Files”/);
  await app.dropFiles("/a.png", { name: "Keywords", role: "entry" });
  assert.equal(arg("elementId"), 3);
  await app.getScreenshot({
    region: { role: "button", name: "Save draft" },
    maxDimension: 800,
  });
  assert.equal(arg("region"), 5);
  assert.equal(arg("maxDimension"), 800);
  assert.deepEqual(await app.getBounds("Save draft"), {
    x: 1,
    y: 2,
    width: 3,
    height: 4,
  });
});
