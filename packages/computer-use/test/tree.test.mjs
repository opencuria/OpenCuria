import { test } from "node:test";
import assert from "node:assert/strict";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/tree.js")} */
const tree = await loadSource(new URL("../src/tree.ts", import.meta.url));

/**
 * @param {Partial<import("../src/tree.js").Node>} overrides
 * @returns {import("../src/tree.js").Node}
 */
function node(overrides = {}) {
  return {
    id: 1,
    parent: null,
    depth: 0,
    role: "push button",
    name: "Save",
    value: "",
    description: "",
    context: "",
    states: ["enabled", "focusable"],
    actions: ["click"],
    line: "push button “Save”",
    ...overrides,
  };
}

test("text patterns match as case-insensitive substrings or RegExps", () => {
  assert.equal(tree.textMatches(undefined, "anything"), true);
  assert.equal(tree.textMatches("SAV", "Save file"), true);
  assert.equal(tree.textMatches(5, "Button 5"), true);
  assert.equal(tree.textMatches(null, "null value"), true);
  assert.equal(tree.textMatches("open", "Save"), false);
  const sticky = /save/gi;
  assert.equal(tree.textMatches(sticky, "Save"), true);
  assert.equal(tree.textMatches(sticky, "Save"), true);
});

test("roles match by name, alias, spacing variant or RegExp over aliases", () => {
  const entry = node({ role: "entry", line: "entry" });
  assert.equal(tree.nodeMatches(entry, { role: "textbox" }), true);
  assert.equal(tree.nodeMatches(entry, { role: "Entry" }), true);
  assert.equal(tree.nodeMatches(entry, { role: "button" }), false);
  assert.equal(
    tree.nodeMatches(node({ role: "list box" }), { role: "listbox" }),
    true,
  );
  assert.equal(
    tree.nodeMatches(node({ role: "tree item" }), { role: "tree-item" }),
    true,
  );
  assert.equal(tree.nodeMatches(entry, { role: /textbox|search/ }), true);
  assert.equal(tree.nodeMatches(entry, { role: /slider/ }), false);
});

test("queries combine id, fields, text and states", () => {
  const field = node({
    id: 7,
    role: "entry",
    name: "Email",
    value: "a@b.c",
    context: "Login",
  });
  assert.equal(tree.nodeMatches(field, { id: 7, name: "mail" }), true);
  assert.equal(tree.nodeMatches(field, { id: 8 }), false);
  assert.equal(
    tree.nodeMatches(field, { value: "b.c", context: /log/i }),
    true,
  );
  assert.equal(tree.nodeMatches(field, { text: "login" }), true);
  assert.equal(
    tree.nodeMatches(field, { states: ["enabled", "!checked"] }),
    true,
  );
  assert.equal(tree.nodeMatches(field, { states: ["!Focusable"] }), false);
  assert.equal(tree.nodeMatches(field, "push button"), true);
  const paragraph = node({ role: "paragraph", name: "", value: "Terms apply" });
  assert.equal(tree.nodeMatches(paragraph, { name: "terms" }), true);
});

test("an exact match compares the trimmed name, ignoring case", () => {
  assert.equal(tree.exact(node(), " save "), true);
  assert.equal(tree.exact(node(), { name: "SAVE" }), true);
  assert.equal(tree.exact(node(), { text: "Save" }), true);
  assert.equal(tree.exact(node(), "Save as"), false);
  assert.equal(tree.exact(node(), /Save/), false);
  assert.equal(tree.exact(node(), { name: 5 }), false);
});

test("purposes tell actionable and editable elements apart", () => {
  const label = node({ role: "label", states: [], actions: [""] });
  assert.equal(tree.suits(label, "any"), true);
  assert.equal(tree.suits(label, "act"), false);
  assert.equal(
    tree.suits(
      node({ role: "label", states: ["focusable"], actions: [] }),
      "act",
    ),
    true,
  );
  assert.equal(
    tree.suits(node({ role: "panel", states: [], actions: ["press"] }), "act"),
    true,
  );
  assert.equal(tree.suits(node(), "act"), true);
  assert.equal(tree.suits(node(), "edit"), false);
  assert.equal(tree.suits(node({ states: ["editable"] }), "edit"), true);
  assert.equal(tree.suits(node({ role: "slider", states: [] }), "edit"), true);
});

test("elements carry only the fields that are set", () => {
  assert.deepEqual(tree.element(node({ id: 3, actions: ["click", ""] })), {
    id: 3,
    role: "push button",
    name: "Save",
    states: ["enabled", "focusable"],
    actions: ["click"],
    line: "3 push button “Save”",
  });
  const field = tree.element(
    node({ value: "v", description: "d", context: "c", actions: [] }),
  );
  assert.deepEqual(
    [field.value, field.description, field.context, field.actions],
    ["v", "d", "c", undefined],
  );
});

test("targets are told apart and described for messages", () => {
  assert.equal(tree.isVec2([10, 20]), true);
  assert.equal(tree.isVec2([10, Infinity]), false);
  assert.equal(tree.isVec2([1, 2, 3]), false);
  assert.equal(tree.isQuery("Save"), true);
  assert.equal(tree.isQuery(/Save/), true);
  assert.equal(tree.isQuery({ role: "button" }), true);
  assert.equal(tree.isQuery([1, 2]), false);
  assert.equal(tree.isQuery(null), false);
  assert.equal(tree.queryObject("Save"), undefined);
  assert.deepEqual(tree.queryObject({ name: "Save" }), { name: "Save" });
  assert.equal(
    tree.describe({
      role: "button",
      name: /save/i,
      index: 1,
      within: [1, 2],
      skip: undefined,
    }),
    '{role:"button",name:/save/i,index:1,within:[1,2]}',
  );
});
