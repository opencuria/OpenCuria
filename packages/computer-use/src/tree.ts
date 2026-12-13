/** Accessibility tree queries and element results. */

export type Vec2 = [number, number];
type Pattern = string | RegExp;
/**
 * A text field of a query. Agent code passes fields unchecked: numbers,
 * booleans and null match as their text, so `{ name: 5 }` finds "Button 5".
 */
export type TextPattern = Pattern | number | boolean | null;
interface QueryObject {
  role?: Pattern;
  name?: TextPattern;
  text?: TextPattern;
  value?: TextPattern;
  description?: TextPattern;
  context?: TextPattern;
  states?: string[];
  id?: number;
  within?: Target;
  index?: number;
}
export type Query = Pattern | QueryObject;
export type Target = number | Vec2 | Query;
export interface ObservationOptions {
  emit?: boolean | undefined;
  disableDiffing?: boolean | undefined;
  root?: Target | undefined;
  maxNodes?: number | undefined;
}
export interface Node {
  id: number;
  parent: number | null;
  depth: number;
  folded?: boolean;
  popup?: boolean;
  role: string;
  name: string;
  value: string;
  description: string;
  context: string;
  states: string[];
  actions: string[];
  line: string;
}
export interface Tree {
  source: string;
  nodes: Node[];
  truncated?: boolean;
  notice?: string;
}
/** What an element lookup returns to agent code. */
export interface ElementInfo {
  id: number;
  role: string;
  name: string;
  value?: string;
  description?: string;
  context?: string;
  states: string[];
  actions?: string[];
  line: string;
}

const ROLE_ALIASES: Record<string, string[]> = {
  button: ["push button", "button", "toggle button", "menu button"],
  textbox: [
    "entry",
    "text",
    "password text",
    "spin button",
    "spin box",
    "search box",
    "terminal",
  ],
  input: [
    "entry",
    "text",
    "password text",
    "spin button",
    "combo box",
    "search box",
  ],
  field: [
    "entry",
    "text",
    "password text",
    "spin button",
    "combo box",
    "search box",
  ],
  checkbox: ["check box", "check menu item", "toggle button", "switch"],
  radio: ["radio button", "radio menu item"],
  combobox: ["combo box"],
  select: ["combo box", "list box", "list"],
  dropdown: ["combo box", "menu button"],
  link: ["link"],
  menuitem: ["menu item", "check menu item", "radio menu item"],
  option: [
    "menu item",
    "list item",
    "option",
    "radio menu item",
    "check menu item",
  ],
  listitem: ["list item"],
  tab: ["page tab"],
  heading: ["heading"],
  dialog: ["dialog", "file chooser", "color chooser", "font chooser"],
  alert: ["alert", "notification"],
  image: ["image", "icon"],
  cell: ["table cell", "cell", "grid cell"],
  row: ["table row", "row", "list item", "tree item"],
  table: ["table", "tree table", "grid"],
  text: ["text", "static", "label", "paragraph", "caption"],
  container: ["panel", "filler", "section", "generic", "group", "unknown"],
  slider: ["slider"],
  spinbutton: ["spin button", "spin box"],
  switch: ["switch", "toggle button"],
};

export function isVec2(value: unknown): value is Vec2 {
  return (
    Array.isArray(value) &&
    value.length === 2 &&
    value.every((item) => typeof item === "number" && Number.isFinite(item))
  );
}

export function isQuery(value: unknown): value is Query {
  return (
    typeof value === "string" ||
    value instanceof RegExp ||
    (typeof value === "object" && value !== null && !Array.isArray(value))
  );
}

/** The object form of a query, or undefined for a plain text pattern. */
export function queryObject(query: Query): QueryObject | undefined {
  return typeof query === "string" || query instanceof RegExp
    ? undefined
    : query;
}

export function describe(value: unknown): string {
  if (value instanceof RegExp) return String(value);
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(describe).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.entries(value)
      .filter(([, item]) => item !== undefined)
      .map(([key, item]) => `${key}:${describe(item)}`)
      .join(",")}}`;
  }
  return String(value);
}

/** A RegExp tests the text; anything else matches as a case-insensitive substring. */
export function textMatches(
  pattern: TextPattern | undefined,
  value: string,
): boolean {
  if (pattern === undefined) return true;
  if (pattern instanceof RegExp) {
    pattern.lastIndex = 0;
    return pattern.test(value);
  }
  return value.toLowerCase().includes(String(pattern).toLowerCase());
}

function compactRole(value: string): string {
  return value.toLowerCase().replace(/[\s_-]/g, "");
}

function roleMatches(pattern: Pattern | undefined, node: Node): boolean {
  if (pattern === undefined) return true;
  if (pattern instanceof RegExp) {
    // /textbox|search/ also means the toolkit roles behind the common names.
    if (textMatches(pattern, node.role)) return true;
    return Object.entries(ROLE_ALIASES).some(
      ([alias, roles]) =>
        roles.includes(node.role) && textMatches(pattern, alias),
    );
  }
  const wanted = compactRole(pattern);
  // "listbox", "list box", "tree-item" and "treeitem" all name the same role.
  return (
    ROLE_ALIASES[wanted]?.includes(node.role) === true ||
    compactRole(node.role) === wanted
  );
}

/** Paragraphs and other text blocks carry their text as the value. */
function nodeName(node: Node): string {
  return node.name || (TEXT_BLOCKS.has(node.role) ? node.value : "");
}

function fieldsMatch(node: Node, query: QueryObject): boolean {
  return (
    textMatches(query.name, nodeName(node)) &&
    textMatches(query.value, node.value) &&
    textMatches(query.description, node.description) &&
    textMatches(query.context, node.context) &&
    (query.text === undefined ||
      textMatches(
        query.text,
        [node.name, node.value, node.description, node.context].join("\n"),
      ))
  );
}

/**
 * Every listed state is set; `!state` requires it to be unset. Agent code
 * passes the field unchecked, so any iterable lists states.
 */
function statesMatch(node: Node, query: QueryObject): boolean {
  for (const state of query.states ?? []) {
    const negated = state.startsWith("!");
    const name = (negated ? state.slice(1) : state).toLowerCase();
    if (node.states.includes(name) === negated) return false;
  }
  return true;
}

export function nodeMatches(node: Node, query: Query): boolean {
  if (typeof query === "string" || query instanceof RegExp)
    return textMatches(query, node.line);
  if (query.id !== undefined && node.id !== query.id) return false;
  return (
    roleMatches(query.role, node) &&
    fieldsMatch(node, query) &&
    statesMatch(node, query)
  );
}

export function exact(node: Node, query: Query): boolean {
  const pattern =
    typeof query === "string"
      ? query
      : query instanceof RegExp
        ? undefined
        : (query.name ?? query.text);
  return (
    typeof pattern === "string" &&
    nodeName(node).toLowerCase().trim() === pattern.toLowerCase().trim()
  );
}

const TEXT_BLOCKS = new Set([
  "paragraph",
  "heading",
  "text",
  "static",
  "label",
  "caption",
  "block quote",
  "list item",
  "table cell",
]);
export type Purpose = "any" | "act" | "edit";
const EDITABLE_ROLES = new Set([
  "combo box",
  "list box",
  "slider",
  "spin button",
  "spin box",
  "check box",
  "radio button",
  "toggle button",
  "switch",
  "page tab list",
]);
const PASSIVE_ROLES = new Set([
  "text",
  "static",
  "label",
  "paragraph",
  "heading",
  "caption",
  "section",
  "panel",
  "generic",
  "filler",
]);
const PASSIVE_ACTIONS = new Set(["", "doDefault", "showContextMenu"]);

export function suits(node: Node, purpose: Purpose): boolean {
  if (purpose === "any") return true;
  if (purpose === "edit")
    return node.states.includes("editable") || EDITABLE_ROLES.has(node.role);
  return (
    !PASSIVE_ROLES.has(node.role) ||
    node.states.includes("focusable") ||
    node.actions.some((action) => !PASSIVE_ACTIONS.has(action))
  );
}

export function element(node: Node): ElementInfo {
  return {
    id: node.id,
    role: node.role,
    name: node.name,
    ...(node.value ? { value: node.value } : {}),
    ...(node.description ? { description: node.description } : {}),
    ...(node.context ? { context: node.context } : {}),
    states: node.states,
    ...(node.actions.length ? { actions: node.actions.filter(Boolean) } : {}),
    line: `${String(node.id)} ${node.line}`,
  };
}
