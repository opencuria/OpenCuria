import { test } from "vitest";
import assert from "node:assert/strict";
import {
  callMethod,
  fakeDesktop,
  loadSource,
  treeNode as node,
} from "./testUtils.mjs";

/** @type {typeof import("../src/app.js") & typeof import("../src/windows.js")} */
const { bindApp, createWindows } = await loadSource(
  new URL("../src/app.ts", import.meta.url),
  new URL("../src/windows.ts", import.meta.url),
);

/**
 * A fake desktop and the app handles bound on it, as getApp binds them.
 * @param {Parameters<typeof fakeDesktop>[0]} [options]
 */
function fake(options) {
  const desktop = fakeDesktop(options);
  const { resolveWindow } = createWindows(desktop.native, desktop.write);
  const context = {
    native: desktop.native,
    write: desktop.write,
    emitImage: desktop.emitImage,
    resolveWindow,
  };
  return {
    ...desktop,
    /**
     * @param {unknown} target
     * @param {{ emit?: boolean }} [options]
     */
    bind: (target, options) => bindApp(context, target, options),
  };
}

test("queries resolve to operable controls, prefer exact names and report ambiguity", async () => {
  const { bind, calls, arg } = fake();
  const app = await bind("Chrome", { emit: false });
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

test("of several matches the exact, operable one with content wins", async () => {
  const { bind, arg } = fake({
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
  const app = await bind("Chrome", { emit: false });
  await app.click({ role: "menu", name: "Format" });
  assert.equal(arg("elementId"), 4);
});

test("an app bound by name follows a replaced window", async () => {
  const { bind, state, output, arg } = fake();
  const app = await bind("Chrome", { emit: false });
  state.windows = [{ id: 8, app: "Chrome", title: "Form - Chrome" }];
  state.failures.push([
    "click",
    "Bind this window again from a fresh inventory",
  ]);
  await app.click({ role: "button", name: "Save" });
  assert.equal(app.windowId, 8);
  assert.equal(arg("windowId"), 8);
  assert.match(output.join(""), /window was replaced; now bound to 8 Chrome/);
  const fixed = await fake().bind({ windowId: 5 }, { emit: false });
  assert.equal(fixed.windowId, 5);
});

test("a stale query target is resolved again once", async () => {
  const { bind, calls, state } = fake();
  const app = await bind("Chrome", { emit: false });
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
  const { bind, state, last } = fake();
  state.nodes = [...state.nodes, ...filler];
  const app = await bind("Chrome");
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
  const { bind, last } = fake({ nodes });
  const app = await bind("Chrome", { emit: false });
  const full = await app.getAXState();
  assert.equal(full.split("\n").length, 3000);
  assert.ok(Buffer.byteLength(last()) <= 32 * 1024 + 1);
  assert.match(last(), /\[Showing \d+ of 2999 lines \(output limit\)/);
});

test("find prints only matches; waitFor waits for appearance and disappearance", async () => {
  const { bind, state, last } = fake();
  const app = await bind("Chrome", { emit: false });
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
  const { bind, calls } = fake();
  const app = await bind("Chrome", { emit: false });
  await assert.rejects(app.waitFor("Never", { timeoutMs: 1300 }));
  assert.ok(
    calls.some(([op, args]) => op === "state" && args["fresh"] === true),
  );
});

test("files, screenshots and bounds pass their targets to the driver", async () => {
  const { bind, arg, last } = fake();
  const app = await bind("Chrome", { emit: false });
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
  const both = await app.getAXStateAndScreenshot();
  assert.match(both.state, /^Accessibility source: at_spi\n1 frame Form/);
  assert.deepEqual([...both.screenshot], [1, 2]);
  assert.equal(arg("image"), true);
  assert.equal(arg("text"), true);
  await app.getAXStateAndScreenshot({ maxNodes: 7, maxDimension: 640 });
  assert.equal(arg("maxNodes"), 7);
  assert.equal(arg("maxDimension"), 640);
  assert.deepEqual(await app.getBounds("Save draft"), {
    x: 1,
    y: 2,
    width: 3,
    height: 4,
  });
});

const BASE = { windowId: 5, identity: "bound-5" };

test("binds the named window and reports its first state unless told not to", async () => {
  const { bind, calls, writes } = fake();
  const app = await bind("Chrome");
  assert.equal(app.windowId, 5);
  assert.deepEqual(app.window, {
    id: 5,
    app: "Chrome",
    title: "Form - Chrome",
  });
  assert.deepEqual(
    calls.find(([op]) => op === "bind"),
    ["bind", { windowId: 5 }],
  );
  const [channel, state] = writes.at(-1) ?? [];
  assert.equal(channel, "cua.state");
  assert.match(state ?? "", /^Accessibility source: at_spi\n1 frame Form/);
  const quiet = fake();
  await quiet.bind("Chrome", { emit: false });
  assert.deepEqual(quiet.writes, []);
});

test("durations, distances, timeouts, queries and paste formats are checked before acting", async () => {
  const { bind, calls } = fake();
  const app = await bind("Chrome", { emit: false });
  const before = calls.length;
  /** @type {[() => Promise<unknown>, RegExp][]} */
  const checks = [
    [() => app.click("Save", { durationMs: -1 }), /durationMs must be/],
    [() => app.click("Save", { durationMs: 1.5 }), /durationMs must be/],
    [() => app.pressKey("Return", { durationMs: -5 }), /durationMs must be/],
    [() => app.scroll("Save", "down", 3), /accepts \{ pixels \}, not pages/],
    [
      () => app.scroll("Save", "down", { pixels: 0 }),
      /pixels must be a positive finite number/,
    ],
    [
      () => app.scroll("Save", "down", { pixels: Infinity }),
      /pixels must be a positive finite number/,
    ],
    [
      () => app.waitFor("Save", { timeoutMs: -1 }),
      /timeoutMs must be a non-negative number/,
    ],
    [
      () => app.waitFor("Save", { timeoutMs: Number.NaN }),
      /timeoutMs must be a non-negative number/,
    ],
    [() => callMethod(app, "find", [42]), /find expects a string, RegExp/],
    [() => callMethod(app, "waitFor", [null]), /waitFor expects a string/],
    [
      () => app.paste("x", { format: "html" }),
      /Linux paste supports only text format/,
    ],
  ];
  for (const [call, message] of checks) await assert.rejects(call(), message);
  assert.equal(calls.length, before);
});

test("actions that need an element refuse coordinates", async () => {
  const { bind } = fake();
  const app = await bind("Chrome", { emit: false });
  /** @type {[string, unknown[], RegExp][]} */
  const refusals = [
    ["scrollIntoView", [[1, 2]], /scrollIntoView needs an element\.$/],
    ["selectText", [[1, 2], "x"], /selectText needs an element\.$/],
    ["setValue", [[1, 2], "x"], /setValue needs an element \(ID or query\)/],
    [
      "performSecondaryAction",
      [[1, 2], "menu"],
      /performSecondaryAction needs an element\.$/,
    ],
    [
      "getBounds",
      [[1, 2]],
      /needs an element \(ID or query\), not coordinates/,
    ],
  ];
  for (const [method, args, message] of refusals)
    await assert.rejects(callMethod(app, method, args), message, method);
});

test("pointer actions send the located element or point", async () => {
  const { bind, calls } = fake();
  const app = await bind("Chrome", { emit: false });
  await app.hover("Save draft");
  assert.deepEqual(calls.at(-1), ["hover", { ...BASE, elementId: 5 }]);
  await app.focus({ role: "entry", name: "Keywords" });
  assert.deepEqual(calls.at(-1), ["focus", { ...BASE, elementId: 3 }]);
  await app.focus([3, 4]);
  assert.deepEqual(calls.at(-1), ["click", { ...BASE, coordinates: [3, 4] }]);
  await app.drag("Save", [10, 20]);
  assert.deepEqual(calls.at(-1), [
    "drag",
    { ...BASE, fromElementId: 4, to: [10, 20] },
  ]);
  await app.drag([1, 2], "Save draft");
  assert.deepEqual(calls.at(-1), [
    "drag",
    { ...BASE, from: [1, 2], toElementId: 5 },
  ]);
  await app.scroll("Save", "down", { pixels: 120 });
  assert.deepEqual(calls.at(-1), [
    "scroll",
    { ...BASE, elementId: 4, direction: "down", pixels: 120 },
  ]);
  await app.scroll([5, 5], "up");
  assert.deepEqual(calls.at(-1), [
    "scroll",
    { ...BASE, coordinates: [5, 5], direction: "up" },
  ]);
  await app.scrollIntoView("Save draft");
  assert.deepEqual(calls.at(-1), [
    "scroll_into_view",
    { ...BASE, elementId: 5 },
  ]);
  await app.click("Save", {
    timeoutMs: 100,
    durationMs: 0,
    clickCount: 2,
    mouseButton: "right",
  });
  assert.deepEqual(calls.at(-1), [
    "click",
    {
      ...BASE,
      elementId: 4,
      durationMs: 0,
      clickCount: 2,
      mouseButton: "right",
    },
  ]);
});

test("typing goes to the focus, an element or a clicked point", async () => {
  const { bind, calls } = fake();
  const app = await bind("Chrome", { emit: false });
  await app.typeText("hi");
  assert.deepEqual(calls.at(-1), ["type_text", { ...BASE, text: "hi" }]);
  await app.typeText("hi", { role: "entry" });
  assert.deepEqual(calls.at(-1), [
    "type_text",
    { ...BASE, text: "hi", elementId: 3 },
  ]);
  const start = calls.length;
  await app.typeText("hi", [7, 8]);
  assert.deepEqual(calls.slice(start), [
    ["click", { ...BASE, coordinates: [7, 8] }],
    ["type_text", { ...BASE, text: "hi" }],
  ]);
  assert.deepEqual(await app.typeCharacters("abc"), { charactersSent: 3 });
  await app.pressKey("ctrl+a", { repeat: 2 });
  assert.deepEqual(calls.at(-1), [
    "press_key",
    { ...BASE, key: "ctrl+a", repeat: 2 },
  ]);
  await app.paste("clip", { format: "text" });
  assert.deepEqual(calls.at(-1), ["type_text", { ...BASE, text: "clip" }]);
});

test("element actions pass their element and options; setValue answers the driver's reply", async () => {
  const { bind, calls } = fake();
  const app = await bind("Chrome", { emit: false });
  await app.selectText({ role: "entry" }, "word", {
    prefix: "a ",
    suffix: " b",
  });
  assert.deepEqual(calls.at(-1), [
    "select_text",
    { ...BASE, elementId: 3, text: "word", prefix: "a ", suffix: " b" },
  ]);
  await app.performSecondaryAction("Save", "showMenu");
  assert.deepEqual(calls.at(-1), [
    "secondary",
    { ...BASE, elementId: 4, action: "showMenu" },
  ]);
  await app.activate();
  assert.deepEqual(calls.at(-1), ["activate", BASE]);
  assert.deepEqual(await app.setValue({ role: "entry" }, 5), { value: 5 });
});

test("find shows at most its limit of matches and notes a partial tree", async () => {
  const buttons = Array.from({ length: 31 }, (_, index) =>
    node(10 + index, `push button Item ${String(index)}`, { parent: 1 }),
  );
  const { bind, last, state, writes } = fake({
    nodes: [node(1, "frame Form", { depth: 0 }), ...buttons],
  });
  const app = await bind("Chrome", { emit: false });
  assert.equal((await app.find({ role: "button" })).length, 31);
  assert.match(last(), /\n39 push button Item 29\n… 1 more \(pass \{ limit \}/);
  await app.find({ role: "button" }, { limit: 2 });
  assert.equal(
    last(),
    "10 push button Item 0\n11 push button Item 1\n… 29 more (pass { limit } or a narrower query)",
  );
  await app.find({ role: "button" }, { limit: 0 });
  assert.match(last(), /^10 push button Item 0\n… 30 more/);
  const printed = writes.length;
  await app.find("Item", { emit: false });
  assert.equal(writes.length, printed);
  state.tree = { truncated: true };
  await app.find("Nothing");
  assert.equal(last(), 'No element matches "Nothing" (the tree was partial)');
});

test("file choosers and drops take their trigger or target and report the files", async () => {
  const { bind, calls, last } = fake();
  const app = await bind("Chrome", { emit: false });
  await app.chooseFiles("/a.txt", { timeoutMs: 500 });
  assert.deepEqual(calls.at(-1), [
    "choose_files",
    { ...BASE, paths: "/a.txt", timeoutMs: 500 },
  ]);
  await app.chooseFiles("/a.txt", { trigger: [3, 4] });
  assert.deepEqual(calls.at(-1)?.[1]["triggerCoordinates"], [3, 4]);
  assert.deepEqual(await app.dropFiles(["/a", "/b"], [9, 9]), {
    files: ["/a", "/b"],
  });
  assert.deepEqual(calls.at(-1), [
    "drop_files",
    { ...BASE, paths: ["/a", "/b"], coordinates: [9, 9] },
  ]);
  assert.equal(last(), "Dropped 2 file(s).");
});

test("a followed window becomes the handle's window", async () => {
  const { bind, state } = fake();
  const app = await bind("Chrome", { emit: false });
  const replacement = { id: 8, app: "Chrome", title: "Form - Chrome" };
  state.windows = [replacement];
  state.failures.push(["hover", "The window was closed"]);
  await app.hover("Save");
  assert.deepEqual(app.window, replacement);
});
