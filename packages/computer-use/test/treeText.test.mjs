import { test } from "node:test";
import assert from "node:assert/strict";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/treeText.js")} */
const text = await loadSource(new URL("../src/treeText.ts", import.meta.url));

/**
 * A tree node; `[id, parent, depth, line]` locate and name it.
 * @param {[number, number | null, number, string]} place
 * @param {Partial<import("../src/tree.js").Node>} overrides
 * @returns {import("../src/tree.js").Node}
 */
function node([id, parent, depth, line], overrides = {}) {
  return {
    id,
    parent,
    depth,
    role: "panel",
    name: "",
    value: "",
    description: "",
    context: "",
    states: [],
    actions: [],
    line,
    ...overrides,
  };
}

/** @param {import("../src/tree.js").Node[]} nodes */
function tree(nodes, notice = "") {
  return { source: "atspi", nodes, ...(notice ? { notice } : {}) };
}

const BEFORE = tree([
  node([1, null, 0, "frame “Editor”"]),
  node([2, 1, 1, "push button “Save”"]),
  node([3, 1, 1, "panel"]),
  node([4, 3, 2, "label “Old”"]),
  node([9, 1, 1, "hidden"], { folded: true }),
]);

test("renders the tree indented, without folded nodes, with its notice", () => {
  assert.equal(
    text.render(tree(BEFORE.nodes, "partial tree")),
    [
      "Accessibility source: atspi",
      "[partial tree]",
      "1 frame “Editor”",
      "\t2 push button “Save”",
      "\t3 panel",
      "\t\t4 label “Old”",
    ].join("\n"),
  );
});

test("limits long output and says how many lines it shows", () => {
  const short = "Accessibility source: atspi\n1 a";
  assert.equal(text.limit(short), short);
  const long = [
    "Accessibility source: atspi",
    ...Array.from({ length: 2000 }, (_, i) => `${String(i)} ${"x".repeat(30)}`),
  ].join("\n");
  const limited = text.limit(long);
  assert.ok(Buffer.byteLength(limited) <= 32 * 1024);
  const lines = limited.split("\n");
  assert.equal(lines[0], "Accessibility source: atspi");
  assert.match(
    lines[1] ?? "",
    /^\[Showing (\d+) of 2000 lines \(output limit\)\./,
  );
  assert.equal(
    Number(/Showing (\d+)/.exec(lines[1] ?? "")?.[1]),
    lines.length - 2,
  );
});

test("diffs added subtrees, changed and moved nodes and removed subtrees", () => {
  const previous = text.baseline(BEFORE);
  assert.equal(previous.has(9), false);
  const after = tree([
    node([1, null, 0, "frame “Editor”"]),
    node([2, 1, 1, "push button “Saved”"]),
    node([5, 1, 1, "dialog “Confirm”"]),
    node([6, 5, 2, "push button “OK”"]),
    node([4, 1, 1, "label “Old”"]),
  ]);
  assert.equal(
    text.diff(previous, after),
    [
      "Accessibility source: atspi — changes since the previous state (+ added, ~ changed, - removed; getAXState({ disableDiffing: true }) shows everything)",
      "~ 2 push button “Saved”",
      "+ 5 dialog “Confirm” (in 1)",
      "\t+ 6 push button “OK”",
      "~ 4 label “Old” (moved to 1)",
      "- 3 panel",
    ].join("\n"),
  );
});

test("counts the descendants of a removed subtree and reports no changes", () => {
  const previous = text.baseline(BEFORE);
  const pruned = tree(
    [
      node([1, null, 0, "frame “Editor”"]),
      node([2, 1, 1, "push button “Save”"]),
    ],
    "notice",
  );
  assert.equal(
    text.diff(previous, pruned).split("\n").slice(1).join("\n"),
    ["[notice]", "- 3 panel (and 1 descendants)"].join("\n"),
  );
  assert.equal(
    text.diff(previous, BEFORE),
    "Accessibility source: atspi\n[No changes since the previous state]",
  );
});
