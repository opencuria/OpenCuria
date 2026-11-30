/** Accessibility tree queries, element results, rendering and diffs. */

export type Vec2 = [number, number];
export type Pattern = string | RegExp;
type QueryObject = {
  role?: Pattern;
  name?: Pattern;
  text?: Pattern;
  value?: Pattern;
  description?: Pattern;
  context?: Pattern;
  states?: string[];
  id?: number;
  within?: Target;
  index?: number;
};
export type Query = Pattern | QueryObject;
export type Target = number | Vec2 | Query;
export type ObservationOptions = { emit?: boolean; disableDiffing?: boolean; root?: Target; maxNodes?: number };
export type Node = {
  id: number; parent: number | null; depth: number; folded?: boolean; popup?: boolean; role: string; name: string; value: string;
  description: string; context: string; states: string[]; actions: string[]; line: string;
};
export type Tree = { source: string; nodes: Node[]; truncated?: boolean; notice?: string };

const MAX_EMITTED_TREE = 32 * 1024;
const ROLE_ALIASES: Record<string, string[]> = {
  button: ['push button', 'button', 'toggle button', 'menu button'],
  textbox: ['entry', 'text', 'password text', 'spin button', 'spin box', 'search box', 'terminal'],
  input: ['entry', 'text', 'password text', 'spin button', 'combo box', 'search box'],
  field: ['entry', 'text', 'password text', 'spin button', 'combo box', 'search box'],
  checkbox: ['check box', 'check menu item', 'toggle button', 'switch'],
  radio: ['radio button', 'radio menu item'],
  combobox: ['combo box'],
  select: ['combo box', 'list box', 'list'],
  dropdown: ['combo box', 'menu button'],
  link: ['link'],
  menuitem: ['menu item', 'check menu item', 'radio menu item'],
  option: ['menu item', 'list item', 'option', 'radio menu item', 'check menu item'],
  listitem: ['list item'],
  tab: ['page tab'],
  heading: ['heading'],
  dialog: ['dialog', 'file chooser', 'color chooser', 'font chooser'],
  alert: ['alert', 'notification'],
  image: ['image', 'icon'],
  cell: ['table cell', 'cell', 'grid cell'],
  row: ['table row', 'row', 'list item', 'tree item'],
  table: ['table', 'tree table', 'grid'],
  text: ['text', 'static', 'label', 'paragraph', 'caption'],
  container: ['panel', 'filler', 'section', 'generic', 'group', 'unknown'],
  slider: ['slider'],
  spinbutton: ['spin button', 'spin box'],
  switch: ['switch', 'toggle button'],
};

export function isVec2(value: unknown): value is Vec2 {
  return Array.isArray(value) && value.length === 2 && value.every((item) => typeof item === 'number' && Number.isFinite(item));
}

export function isQuery(value: unknown): value is Query {
  return typeof value === 'string' || value instanceof RegExp || (typeof value === 'object' && value !== null && !Array.isArray(value));
}

export function describe(value: unknown): string {
  if (value instanceof RegExp) return String(value);
  if (typeof value === 'string') return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(describe).join(',')}]`;
  if (value && typeof value === 'object') {
    return `{${Object.entries(value).filter(([, item]) => item !== undefined).map(([key, item]) => `${key}:${describe(item)}`).join(',')}}`;
  }
  return String(value);
}

export function textMatches(pattern: Pattern | undefined, value: string): boolean {
  if (pattern === undefined) return true;
  if (pattern instanceof RegExp) {
    pattern.lastIndex = 0;
    return pattern.test(value);
  }
  return value.toLowerCase().includes(String(pattern).toLowerCase());
}

function roleMatches(pattern: Pattern | undefined, node: Node): boolean {
  if (pattern === undefined) return true;
  if (pattern instanceof RegExp) {
    // /textbox|search/ also means the toolkit roles behind the common names.
    if (textMatches(pattern, node.role)) return true;
    return Object.entries(ROLE_ALIASES).some(([alias, roles]) => roles.includes(node.role) && textMatches(pattern, alias));
  }
  const compact = (value: string) => value.toLowerCase().replace(/[\s_-]/g, '');
  const wanted = compact(pattern);
  // "listbox", "list box", "tree-item" and "treeitem" all name the same role.
  return ROLE_ALIASES[wanted]?.includes(node.role) || compact(node.role) === wanted;
}

export function nodeMatches(node: Node, query: Query): boolean {
  if (typeof query === 'string' || query instanceof RegExp) return textMatches(query, node.line);
  if (query.id !== undefined && node.id !== query.id) return false;
  if (!roleMatches(query.role, node)) return false;
  // Paragraphs and other text blocks carry their text as the value.
  const name = node.name || (TEXT_BLOCKS.has(node.role) ? node.value : '');
  if (!textMatches(query.name, name)) return false;
  if (!textMatches(query.value, node.value)) return false;
  if (!textMatches(query.description, node.description)) return false;
  if (!textMatches(query.context, node.context)) return false;
  if (query.text !== undefined && !textMatches(query.text, [node.name, node.value, node.description, node.context].join('\n'))) return false;
  for (const state of query.states ?? []) {
    const negated = state.startsWith('!');
    const name = (negated ? state.slice(1) : state).toLowerCase();
    if (node.states.includes(name) === negated) return false;
  }
  return true;
}

export function exact(node: Node, query: Query): boolean {
  const pattern = typeof query === 'string' ? query : query instanceof RegExp ? undefined : query.name ?? query.text;
  const name = node.name || (TEXT_BLOCKS.has(node.role) ? node.value : '');
  return typeof pattern === 'string' && name.toLowerCase().trim() === pattern.toLowerCase().trim();
}

const TEXT_BLOCKS = new Set(['paragraph', 'heading', 'text', 'static', 'label', 'caption', 'block quote', 'list item', 'table cell']);
export type Purpose = 'any' | 'act' | 'edit';
const EDITABLE_ROLES = new Set(['combo box', 'list box', 'slider', 'spin button', 'spin box', 'check box', 'radio button', 'toggle button', 'switch', 'page tab list']);

export function suits(node: Node, purpose: Purpose): boolean {
  if (purpose === 'any') return true;
  if (purpose === 'edit') return node.states.includes('editable') || EDITABLE_ROLES.has(node.role);
  return !['text', 'static', 'label', 'paragraph', 'heading', 'caption', 'section', 'panel', 'generic', 'filler'].includes(node.role)
    || node.states.includes('focusable') || node.actions.some((action) => !['', 'doDefault', 'showContextMenu'].includes(action));
}

export function element(node: Node) {
  const result: Record<string, unknown> = { id: node.id, role: node.role, name: node.name };
  if (node.value) result.value = node.value;
  if (node.description) result.description = node.description;
  if (node.context) result.context = node.context;
  result.states = node.states;
  if (node.actions.length) result.actions = node.actions.filter(Boolean);
  result.line = `${node.id} ${node.line}`;
  return result;
}

export function render(tree: Tree): string {
  const lines = [`Accessibility source: ${tree.source}`];
  if (tree.notice) lines.push(`[${tree.notice}]`);
  for (const node of tree.nodes) if (!node.folded) lines.push(`${'\t'.repeat(node.depth)}${node.id} ${node.line}`);
  return lines.join('\n');
}

export function limit(text: string): string {
  if (Buffer.byteLength(text) <= MAX_EMITTED_TREE) return text;
  const lines = text.split('\n');
  const kept: string[] = [];
  let size = 200;
  for (const line of lines) {
    size += Buffer.byteLength(line) + 1;
    if (size > MAX_EMITTED_TREE) break;
    kept.push(line);
  }
  kept.splice(1, 0, `[Showing ${kept.length - 1} of ${lines.length - 1} lines (output limit). Use app.find(query) or getAXState({ root }) for the rest.]`);
  return kept.join('\n');
}

export type Baseline = Map<number, { line: string; parent: number | null }>;

export function baseline(tree: Tree): Baseline {
  return new Map(tree.nodes.filter((node) => !node.folded).map((node) => [node.id, { line: node.line, parent: node.parent }]));
}

export function diff(previous: Baseline, full: Tree): string {
  const tree = { ...full, nodes: full.nodes.filter((node) => !node.folded) };
  const current = new Map(tree.nodes.map((node) => [node.id, node]));
  const added = new Set(tree.nodes.filter((node) => !previous.has(node.id)).map((node) => node.id));
  const lines: string[] = [];
  for (const node of tree.nodes) {
    const before = previous.get(node.id);
    if (added.has(node.id)) {
      if (node.parent !== null && added.has(node.parent)) continue;
      const base = node.depth;
      lines.push(`+ ${node.id} ${node.line}${node.parent !== null ? ` (in ${node.parent})` : ''}`);
      const stack = new Set([node.id]);
      for (const child of tree.nodes.slice(tree.nodes.indexOf(node) + 1)) {
        if (child.parent === null || !stack.has(child.parent) || !added.has(child.id)) {
          if (child.depth <= base) break;
          continue;
        }
        stack.add(child.id);
        lines.push(`${'\t'.repeat(child.depth - base)}+ ${child.id} ${child.line}`);
      }
    } else if (before && (before.line !== node.line || before.parent !== node.parent)) {
      lines.push(`~ ${node.id} ${node.line}${before.parent !== node.parent ? ` (moved to ${node.parent})` : ''}`);
    }
  }
  const removed = [...previous.entries()].filter(([id]) => !current.has(id));
  const removedIds = new Set(removed.map(([id]) => id));
  for (const [id, entry] of removed) {
    if (entry.parent !== null && removedIds.has(entry.parent)) continue;
    let descendants = 0;
    const pending = [id];
    while (pending.length) {
      const parent = pending.pop();
      for (const [other, value] of removed) if (value.parent === parent) { descendants++; pending.push(other); }
    }
    lines.push(`- ${id} ${entry.line}${descendants ? ` (and ${descendants} descendants)` : ''}`);
  }
  const header = `Accessibility source: ${tree.source} — changes since the previous state (+ added, ~ changed, - removed; getAXState({ disableDiffing: true }) shows everything)`;
  if (!lines.length) return `Accessibility source: ${tree.source}\n[No changes since the previous state]`;
  return [header, ...(tree.notice ? [`[${tree.notice}]`] : []), ...lines].join('\n');
}
