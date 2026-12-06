// Adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-highlights/LICENSE.
/** One listed workspace entry, relative to the browsed root. */
export interface ProjectEntry {
  readonly path: string;
  readonly kind: "file" | "directory";
  readonly ignored?: boolean;
}

export interface FileTreeNode {
  readonly path: string;
  readonly name: string;
  readonly kind: ProjectEntry["kind"];
  readonly ignored?: boolean;
  readonly children: readonly FileTreeNode[];
}

export interface VisibleFileTreeNode {
  readonly node: FileTreeNode;
  readonly depth: number;
}

interface MutableFileTreeNode {
  path: string;
  name: string;
  kind: ProjectEntry["kind"];
  ignored?: boolean;
  children: Map<string, MutableFileTreeNode>;
}

function createMutableNode(
  path: string,
  name: string,
  kind: ProjectEntry["kind"],
): MutableFileTreeNode {
  return {
    path,
    name,
    kind,
    children: new Map(),
  };
}

function freezeNode(node: MutableFileTreeNode): FileTreeNode {
  return {
    path: node.path,
    name: node.name,
    kind: node.kind,
    ...(node.ignored ? { ignored: true } : {}),
    children: [...node.children.values()].sort(compareNodes).map(freezeNode),
  };
}

const fileNameCollator = new Intl.Collator(undefined, {
  numeric: true,
  sensitivity: "base",
});

function compareNodes(
  left: Pick<FileTreeNode, "kind" | "name">,
  right: Pick<FileTreeNode, "kind" | "name">,
): number {
  if (left.kind !== right.kind) {
    return left.kind === "directory" ? -1 : 1;
  }
  return fileNameCollator.compare(left.name, right.name);
}

export function buildFileTree(
  entries: readonly ProjectEntry[],
): readonly FileTreeNode[] {
  const root = createMutableNode("", "", "directory");

  for (const entry of entries) {
    const parts = entry.path.split("/").filter(Boolean);
    if (parts.length === 0) {
      continue;
    }

    let current = root;
    for (let index = 0; index < parts.length; index += 1) {
      const part = parts[index];
      if (!part) {
        continue;
      }

      const path = parts.slice(0, index + 1).join("/");
      const isLeaf = index === parts.length - 1;
      const kind = isLeaf ? entry.kind : "directory";
      let child = current.children.get(part);
      if (!child) {
        child = createMutableNode(path, part, kind);
        current.children.set(part, child);
      } else if (isLeaf) {
        child.kind = entry.kind;
      }
      if (isLeaf && entry.ignored) child.ignored = true;
      current = child;
    }
  }

  return [...root.children.values()].sort(compareNodes).map(freezeNode);
}

interface FlattenContext {
  readonly output: VisibleFileTreeNode[];
  readonly expanded: ReadonlySet<string>;
  /** Paths found by a search; null when not searching. */
  readonly searchResultPaths: ReadonlySet<string> | null;
}

/** A searched tree shows every folder; otherwise only expanded ones. */
function showsChildren(context: FlattenContext, node: FileTreeNode): boolean {
  if (node.kind !== "directory") return false;
  return context.searchResultPaths !== null || context.expanded.has(node.path);
}

/** Flattens the children; true when one of them matches the search. */
function flattenChildren(
  context: FlattenContext,
  node: FileTreeNode,
  depth: number,
): boolean {
  let matches = false;
  for (const child of node.children) {
    if (flattenNode(context, child, depth + 1)) matches = true;
  }
  return matches;
}

/** Adds the node and its visible descendants; true when one matches the search. */
function flattenNode(
  context: FlattenContext,
  node: FileTreeNode,
  depth: number,
): boolean {
  const { output, searchResultPaths } = context;
  const start = output.length;
  output.push({ node, depth });
  const descendantMatches =
    showsChildren(context, node) && flattenChildren(context, node, depth);
  if (searchResultPaths === null) return descendantMatches;
  const found = searchResultPaths.has(node.path) || descendantMatches;
  if (!found) output.length = start;
  return found;
}

export function flattenFileTree(input: {
  readonly nodes: readonly FileTreeNode[];
  readonly expanded: ReadonlySet<string>;
  // Null restores normal directory expansion; an empty set is a search with no results.
  readonly searchResultPaths?: ReadonlySet<string> | null;
}): readonly VisibleFileTreeNode[] {
  const context: FlattenContext = {
    output: [],
    expanded: input.expanded,
    searchResultPaths: input.searchResultPaths ?? null,
  };
  for (const node of input.nodes) flattenNode(context, node, 0);
  return context.output;
}
