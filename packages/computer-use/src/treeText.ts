/** Accessibility trees as agent-facing text: full renders, limits and diffs. */

import type { Node, Tree } from "./tree.js";

const MAX_EMITTED_TREE = 32 * 1024;

export type Baseline = Map<number, { line: string; parent: number | null }>;

function nodeLine(node: Node): string {
  return `${String(node.id)} ${node.line}`;
}

export function render(tree: Tree): string {
  const lines = [`Accessibility source: ${tree.source}`];
  if (tree.notice) lines.push(`[${tree.notice}]`);
  for (const node of tree.nodes)
    if (!node.folded) lines.push(`${"\t".repeat(node.depth)}${nodeLine(node)}`);
  return lines.join("\n");
}

export function limit(text: string): string {
  if (Buffer.byteLength(text) <= MAX_EMITTED_TREE) return text;
  const lines = text.split("\n");
  const kept: string[] = [];
  let size = 200;
  for (const line of lines) {
    size += Buffer.byteLength(line) + 1;
    if (size > MAX_EMITTED_TREE) break;
    kept.push(line);
  }
  kept.splice(
    1,
    0,
    `[Showing ${String(kept.length - 1)} of ${String(lines.length - 1)} lines (output limit). Use app.find(query) or getAXState({ root }) for the rest.]`,
  );
  return kept.join("\n");
}

export function baseline(tree: Tree): Baseline {
  return new Map(
    tree.nodes
      .filter((node) => !node.folded)
      .map((node) => [node.id, { line: node.line, parent: node.parent }]),
  );
}

/** An added node with its added descendants, indented below it. */
function addedSubtree(
  nodes: readonly Node[],
  node: Node,
  added: ReadonlySet<number>,
): string[] {
  const base = node.depth;
  const lines = [
    `+ ${nodeLine(node)}${node.parent !== null ? ` (in ${String(node.parent)})` : ""}`,
  ];
  const stack = new Set([node.id]);
  for (const child of nodes.slice(nodes.indexOf(node) + 1)) {
    const inSubtree =
      child.parent !== null && stack.has(child.parent) && added.has(child.id);
    if (!inSubtree) {
      if (child.depth <= base) break;
      continue;
    }
    stack.add(child.id);
    lines.push(`${"\t".repeat(child.depth - base)}+ ${nodeLine(child)}`);
  }
  return lines;
}

/** Lines for added (`+`) and changed (`~`) nodes, in tree order. */
function currentChanges(previous: Baseline, nodes: readonly Node[]): string[] {
  const added = new Set(
    nodes.filter((node) => !previous.has(node.id)).map((node) => node.id),
  );
  const lines: string[] = [];
  for (const node of nodes) {
    const before = previous.get(node.id);
    if (added.has(node.id)) {
      if (node.parent === null || !added.has(node.parent))
        lines.push(...addedSubtree(nodes, node, added));
    } else if (
      before &&
      (before.line !== node.line || before.parent !== node.parent)
    ) {
      const moved =
        before.parent !== node.parent
          ? ` (moved to ${String(node.parent)})`
          : "";
      lines.push(`~ ${nodeLine(node)}${moved}`);
    }
  }
  return lines;
}

/** Lines for removed (`-`) subtrees, each with its number of descendants. */
function removedChanges(
  previous: Baseline,
  current: ReadonlySet<number>,
): string[] {
  const removed = [...previous.entries()].filter(([id]) => !current.has(id));
  const removedIds = new Set(removed.map(([id]) => id));
  const lines: string[] = [];
  for (const [id, entry] of removed) {
    if (entry.parent !== null && removedIds.has(entry.parent)) continue;
    const descendants = countDescendants(id, removed);
    lines.push(
      `- ${String(id)} ${entry.line}${descendants ? ` (and ${String(descendants)} descendants)` : ""}`,
    );
  }
  return lines;
}

function countDescendants(
  id: number,
  removed: readonly [number, { parent: number | null }][],
): number {
  let descendants = 0;
  const pending = [id];
  while (pending.length) {
    const parent = pending.pop();
    for (const [other, value] of removed)
      if (value.parent === parent) {
        descendants++;
        pending.push(other);
      }
  }
  return descendants;
}

export function diff(previous: Baseline, full: Tree): string {
  const nodes = full.nodes.filter((node) => !node.folded);
  const lines = [
    ...currentChanges(previous, nodes),
    ...removedChanges(previous, new Set(nodes.map((node) => node.id))),
  ];
  if (!lines.length)
    return `Accessibility source: ${full.source}\n[No changes since the previous state]`;
  const header = `Accessibility source: ${full.source} — changes since the previous state (+ added, ~ changed, - removed; getAXState({ disableDiffing: true }) shows everything)`;
  return [header, ...(full.notice ? [`[${full.notice}]`] : []), ...lines].join(
    "\n",
  );
}
