import {
  GIT_GRAPH_COLOR_COUNT,
  GIT_GRAPH_CURVE_FACTOR_ROUNDED,
  type GitGraphLayout,
} from "@opencuria/chat-core/gitGraph";

export interface GraphGeometry {
  /** Row height in points; one commit per row. */
  rowHeight: number;
  /** Horizontal lane step in points. */
  gridX: number;
  /** Left inset of lane 0's centre. */
  offsetX: number;
}

interface GraphRowPath {
  d: string;
  colour: number;
}

export interface GraphRow {
  paths: GraphRowPath[];
  node: { cx: number; colour: number; current: boolean } | null;
}

interface Point {
  x: number;
  y: number;
}

const fmt = (value: number) => Number(value.toFixed(1));

function lerp(a: Point, b: Point): Point {
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
}

/** `x,y` of a point moved up by `shiftY`, rounded for the path. */
function coordinate(point: Point, shiftY: number): string {
  return `${String(fmt(point.x))},${String(fmt(point.y - shiftY))}`;
}

function cubic(points: [Point, Point, Point, Point], shiftY: number): string {
  const [p0, p1, p2, p3] = points;
  return `M${coordinate(p0, shiftY)}C${coordinate(p1, shiftY)} ${coordinate(p2, shiftY)} ${coordinate(p3, shiftY)}`;
}

/** Lanes the graph needs (widest row) — sizes the graph column. */
export function graphLaneCount(layout: GitGraphLayout): number {
  let lanes = 1;
  for (const vertex of layout.vertices) lanes = Math.max(lanes, vertex.nextX);
  return lanes;
}

/** Column width for `lanes` lanes at the given geometry. */
export function graphColumnWidth(
  lanes: number,
  geometry: GraphGeometry,
): number {
  return 2 * geometry.offsetX + Math.max(0, lanes - 1) * geometry.gridX;
}

interface RowPainter {
  rows: GraphRow[];
  h: number;
  curve: number;
  px: (x: number) => number;
  py: (y: number) => number;
}

/** Draws one lane segment between two adjacent rows into both rows. */
function paintSegment(
  painter: RowPainter,
  segment: GitGraphLayout["branches"][number]["segments"][number],
  colour: number,
): void {
  const { rows, h, curve, px, py } = painter;
  const top = Math.min(segment.p1.y, segment.p2.y);
  const upper = segment.p1.y <= segment.p2.y ? segment.p1 : segment.p2;
  const lower = upper === segment.p1 ? segment.p2 : segment.p1;
  if (lower.y - upper.y !== 1) return;
  const a = { x: px(upper.x), y: py(upper.y) };
  const b = { x: px(lower.x), y: py(lower.y) };
  if (a.x === b.x) {
    rows[top]?.paths.push({
      d: `M${String(fmt(a.x))},${String(fmt(h / 2))}L${String(fmt(a.x))},${String(fmt(h))}`,
      colour,
    });
    rows[top + 1]?.paths.push({
      d: `M${String(fmt(b.x))},0L${String(fmt(b.x))},${String(fmt(h / 2))}`,
      colour,
    });
    return;
  }
  const p1 = { x: a.x, y: a.y + curve };
  const p2 = { x: b.x, y: b.y - curve };
  const m01 = lerp(a, p1);
  const m12 = lerp(p1, p2);
  const m23 = lerp(p2, b);
  const m012 = lerp(m01, m12);
  const m123 = lerp(m12, m23);
  const mid = { x: (m012.x + m123.x) / 2, y: (top + 1) * h };
  rows[top]?.paths.push({ d: cubic([a, m01, m012, mid], top * h), colour });
  rows[top + 1]?.paths.push({
    d: cubic([mid, m123, m23, b], (top + 1) * h),
    colour,
  });
}

/**
 * Split the shared vscode-git-graph layout into per-row drawings, so a
 * virtualized native list can draw each commit row on its own. Every lane
 * segment joins two adjacent rows; it is cut at their boundary — straight
 * lanes into two halves, rounded transitions by splitting the same cubic
 * Bézier the webapp draws at t = ½ (its midpoint lies on the boundary).
 */
export function buildGraphRows(
  layout: GitGraphLayout,
  geometry: GraphGeometry,
): GraphRow[] {
  const { rowHeight: h, gridX, offsetX } = geometry;
  const painter: RowPainter = {
    rows: layout.vertices.map(() => ({ paths: [], node: null })),
    h,
    curve: h * GIT_GRAPH_CURVE_FACTOR_ROUNDED,
    px: (x) => x * gridX + offsetX,
    py: (y) => y * h + h / 2,
  };
  for (const branch of layout.branches) {
    const colour = branch.colour % GIT_GRAPH_COLOR_COUNT;
    for (const segment of branch.segments)
      paintSegment(painter, segment, colour);
  }
  const { rows, px } = painter;
  layout.vertices.forEach((vertex, index) => {
    const row = rows[vertex.id] ?? rows[index];
    if (row)
      row.node = {
        cx: px(vertex.x),
        colour: vertex.colour % GIT_GRAPH_COLOR_COUNT,
        current: vertex.isCurrent,
      };
  });
  return rows;
}
