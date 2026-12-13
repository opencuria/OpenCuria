import { onTestFinished, test, vi } from "vitest";
import assert from "node:assert/strict";
import {
  callMethod,
  fakeDesktop,
  loadSource,
  treeNode as node,
} from "./testUtils.mjs";

/** @type {typeof import("../src/appSession.js") & typeof import("../src/windows.js")} */
const { AppSession, createWindows } = await loadSource(
  new URL("../src/appSession.ts", import.meta.url),
  new URL("../src/windows.ts", import.meta.url),
);

/** @typedef {import("../src/windows.js").ResolveWindow} ResolveWindow */

const CHROME = { id: 5, app: "Chrome", title: "Form - Chrome" };
const REPLACEMENT = { id: 8, app: "Chrome", title: "Form - Chrome" };

/**
 * A session bound on a fake desktop; `lookup` may wrap the window lookup.
 * @param {unknown} [target]
 * @param {(resolve: ResolveWindow) => ResolveWindow} [lookup]
 */
async function bound(target = "Chrome", lookup = (resolve) => resolve) {
  const desktop = fakeDesktop();
  const { resolveWindow } = createWindows(desktop.native, desktop.write);
  const session = await AppSession.bind(
    {
      native: desktop.native,
      write: desktop.write,
      emitImage: desktop.emitImage,
      resolveWindow: lookup(resolveWindow),
    },
    target,
  );
  return { ...desktop, session };
}

/**
 * How often the session bound a window.
 * @param {[string, unknown][]} calls
 */
function binds(calls) {
  return calls.filter(([op]) => op === "bind").length;
}

test("binds the window a target names and sends its identity with every action", async () => {
  const { session, writes } = await bound();
  assert.deepEqual(session.window, CHROME);
  assert.deepEqual(session.base(), { windowId: 5, identity: "bound-5" });
  session.write("observed");
  assert.deepEqual(writes.at(-1), ["cua.state", "observed"]);
});

test("element IDs pass through unread; coordinates and other values are refused", async () => {
  const { session, calls } = await bound();
  const before = calls.length;
  assert.equal(await session.elementId(42), 42);
  assert.deepEqual(await session.locate([1, 2]), { coordinates: [1, 2] });
  assert.equal(calls.length, before);
  await assert.rejects(session.elementId(1.5), /Element IDs are integers/);
  await assert.rejects(
    session.elementId([1, 2]),
    /needs an element \(ID or query\), not coordinates/,
  );
  await assert.rejects(
    callMethod(session, "elementId", [true]),
    /Pass an element ID, a query/,
  );
  assert.deepEqual(await session.locate("Save draft"), { elementId: 5 });
});

test("an index picks among the matches; no match times out with a hint", async () => {
  const { session, state, calls } = await bound();
  assert.equal(await session.elementId({ role: "button", index: 1 }), 5);
  await assert.rejects(
    session.elementId({ role: "button", index: 5 }, 0),
    /No element matches \{role:"button",index:5\} after 0 ms\. Use app\.find\(\)/,
  );
  state.tree = { truncated: true };
  await assert.rejects(
    session.elementId("Nothing", 0),
    /after 0 ms \(the tree was partial; pass within\/root\)/,
  );
  await session.candidates({ name: "Save", within: 1 });
  assert.equal(calls.at(-1)?.[1]["root"], 1);
});

test("a window bound by ID does not follow a replacement; other failures are not retried", async () => {
  // The window is still there: an app bound by name would bind it again.
  const byId = await bound({ windowId: 5 });
  byId.state.failures.push(["click", "Bind this window again"]);
  await assert.rejects(byId.session.call("click"), /Bind this window again/);
  assert.equal(binds(byId.calls), 1);
  const byName = await bound();
  byName.state.failures.push(["click", "Element 4 is disabled"]);
  await assert.rejects(byName.session.call("click"), /is disabled/);
  assert.equal(binds(byName.calls), 1);
});

test("an app bound by name follows the one replacement and forgets its reported trees", async () => {
  const { session, state, last, calls } = await bound();
  /** @type {number[]} */
  const rebound = [];
  session.onRebound = (window) => {
    rebound.push(window.id);
  };
  session.emitState("key", await session.readTree(), {});
  session.emitState("key", await session.readTree(), {});
  assert.match(last(), /No changes since the previous state/);
  state.windows = [REPLACEMENT];
  state.failures.push(["state", "The window is not visible"]);
  session.emitState("key", await session.readTree(), {});
  assert.match(last(), /^Accessibility source: at_spi\n1 frame Form/);
  assert.deepEqual(rebound, [8]);
  assert.deepEqual(session.base(), { windowId: 8, identity: "bound-8" });
  assert.equal(calls.at(-1)?.[1]["windowId"], 8);
});

test("of several replacement windows none is guessed", async () => {
  const { session, state } = await bound();
  state.windows = [
    { id: 7, app: "Chrome", title: "A" },
    { id: 8, app: "Chrome", title: "B" },
  ];
  state.failures.push(["click", "The window was closed"]);
  await assert.rejects(session.call("click"), /Several windows match "Chrome"/);
});

test("without a replacement window the app is started again; if that fails the call's error stands", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  onTestFinished(() => {
    vi.useRealTimers();
  });
  /** @type {(boolean | undefined)[]} */
  const launches = [];
  let relaunch = true;
  /** @param {ResolveWindow} resolve @returns {ResolveWindow} */
  const lookup = (resolve) => async (target, timeoutMs, launch) => {
    launches.push(launch);
    if (launch === false) {
      vi.advanceTimersByTime(9000); // The replacement wait (8 s) runs out.
      throw new Error("No open window matches");
    }
    if (launch && !relaunch) throw new Error("Could not launch");
    return await resolve(target, timeoutMs, launch);
  };
  const { session, state } = await bound("Chrome", lookup);
  state.windows = [REPLACEMENT];
  state.failures.push(["click", "The window was closed"]);
  await session.call("click");
  assert.deepEqual(launches, [undefined, false, true]);
  assert.equal(session.window.id, 8);
  relaunch = false;
  state.failures.push(["click", "The window was closed"]);
  await assert.rejects(session.call("click"), /^Error: The window was closed$/);
});

test("act resolves a stale query target once more; IDs and other errors are not retried", async () => {
  const { session } = await bound();
  /**
   * @param {import("../src/tree.js").Target} target
   * @param {string} message
   */
  const runs = async (target, message) => {
    let count = 0;
    await assert.rejects(
      session.act(target, undefined, () => {
        count += 1;
        return Promise.reject(new Error(message));
      }),
    );
    return count;
  };
  assert.equal(await runs("Save", "Element 4 was replaced"), 2);
  assert.equal(await runs("Save", "Element 4 no longer exists"), 2);
  assert.equal(await runs(4, "Element 4 no longer exists"), 1);
  assert.equal(await runs("Save", "Element 4 is disabled"), 1);
});

test("a tree that changed almost everywhere is shown in full; a silent report keeps the baseline", async () => {
  const { session, state, last, writes } = await bound();
  session.emitState("key", await session.readTree(), {});
  const other = node(20, "frame Other", { depth: 0 });
  state.nodes = [other, node(21, "push button Elsewhere", { parent: 20 })];
  session.emitState("key", await session.readTree(), {});
  assert.match(last(), /^Accessibility source: at_spi\n20 frame Other/);
  const filler = Array.from({ length: 40 }, (_, index) =>
    node(100 + index, `text Paragraph ${String(index)}`, {
      parent: 20,
      role: "static",
    }),
  );
  state.nodes = [...state.nodes, ...filler];
  session.emitState("key", await session.readTree(), {});
  state.nodes = [other, ...filler];
  const printed = writes.length;
  const full = session.emitState("key", await session.readTree(), {
    emit: false,
  });
  assert.match(full, /^Accessibility source: at_spi\n20 frame Other\n/);
  assert.doesNotMatch(full, /Elsewhere/);
  assert.equal(writes.length, printed);
  session.emitState("key", await session.readTree(), {});
  assert.match(last(), /changes since the previous state/);
  assert.match(last(), /- 21 push button Elsewhere/);
});

test("screenshots note a region or scale and may stay unshown", async () => {
  const { session, state, output, last, arg } = await bound();
  assert.deepEqual([...(await session.screenshot({}))], [1, 2]);
  assert.equal(last(), "[image]");
  state.shot = { scale: 0.5, region: [1, 2, 3, 4] };
  await session.screenshot({ region: [1, 2, 3, 4], maxDimension: 100 });
  assert.deepEqual(arg("region"), [1, 2, 3, 4]);
  assert.equal(arg("maxDimension"), 100);
  assert.equal(arg("text"), false);
  assert.equal(
    last(),
    "[Screenshot 2×1 of window region 1,2,3,4, scale 0.5. Coordinates read from this image work directly with click/scroll/drag.]",
  );
  const shown = output.length;
  await session.screenshot({ emit: false });
  assert.equal(output.length, shown);
});

test("state and screenshot come from one driver read", async () => {
  const { session, state, arg, output } = await bound();
  const reads = state.reads;
  const both = await session.stateAndScreenshot({ root: 1, maxNodes: 50 });
  assert.equal(state.reads, reads + 1);
  assert.match(both.state, /^Accessibility source: at_spi\n1 frame Form/);
  assert.deepEqual([...both.screenshot], [1, 2]);
  assert.equal(arg("image"), true);
  assert.equal(arg("text"), true);
  assert.equal(arg("root"), 1);
  assert.equal(arg("maxNodes"), 50);
  assert.deepEqual(output.slice(-2), [both.state, "[image]"]);
});

test("state and screenshot of the whole window may stay unshown", async () => {
  const { session, arg, output } = await bound();
  const shown = output.length;
  const both = await session.stateAndScreenshot({ emit: false });
  assert.match(both.state, /^Accessibility source: at_spi\n1 frame Form/);
  assert.deepEqual([...both.screenshot], [1, 2]);
  assert.equal(arg("root"), undefined);
  assert.equal(output.length, shown);
});

test("waitFor names an element that stays when it should go and reports at most five matches", async () => {
  const { session, state, writes, last } = await bound();
  await assert.rejects(
    session.waitFor("Save draft", { timeout: 0, gone: true, emit: false }),
    /waitFor timed out after 0 ms: "Save draft" is still present \(5 push button Save draft\)/,
  );
  const printed = writes.length;
  const found = await session.waitFor("Save", {
    timeout: 0,
    gone: false,
    emit: false,
  });
  assert.equal(found?.id, 4);
  assert.equal(writes.length, printed);
  state.nodes = [
    node(1, "frame Form", { depth: 0 }),
    ...Array.from({ length: 6 }, (_, index) =>
      node(10 + index, `push button Item ${String(index)}`, { parent: 1 }),
    ),
  ];
  await session.waitFor(
    { role: "button" },
    { timeout: 0, gone: false, emit: true },
  );
  assert.equal(last().split("\n").length, 5);
});
