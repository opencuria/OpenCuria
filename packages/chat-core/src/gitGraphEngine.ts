/**
 * Git graph layout engine: a port of the `Vertex` / `Branch` classes and the
 * `Graph.loadCommits` + `determinePath` passes of vscode-git-graph's
 * `web/graph.ts`, without DOM/SVG rendering. `gitGraph.ts` exports its result.
 */

import type { GitCommit } from "./gitTypes";

/** Logical graph coordinate (column / row). */
export interface GraphPoint {
  x: number;
  y: number;
}

/** A single logical line on a branch. */
export interface GraphSegment {
  p1: GraphPoint;
  p2: GraphPoint;
  /** True => transition locked to p1, false => locked to p2. */
  lockedFirst: boolean;
}

const NULL_VERTEX_ID = -1;

type VertexOrNull = EngineVertex | null;

interface UnavailablePoint {
  connectsTo: VertexOrNull;
  onBranch: EngineBranch | null;
}

/** The vertex a branch is being drawn from and the next parent it heads to. */
interface BranchWalk {
  vertex: EngineVertex;
  parent: VertexOrNull;
  last: GraphPoint;
}

export class EngineBranch {
  private readonly colour: number;
  private lines: GraphSegment[] = [];

  constructor(colour: number) {
    this.colour = colour;
  }

  public addLine(p1: GraphPoint, p2: GraphPoint, lockedFirst: boolean): void {
    this.lines.push({ p1, p2, lockedFirst });
  }

  public getColour(): number {
    return this.colour;
  }

  public getLines(): readonly GraphSegment[] {
    return this.lines;
  }
}

export class EngineVertex {
  public readonly id: number;

  private x = 0;
  private parents: EngineVertex[] = [];
  private nextParent = 0;
  private onBranch: EngineBranch | null = null;
  private isCurrent = false;
  private nextX = 0;
  private connections: UnavailablePoint[] = [];

  constructor(id: number) {
    this.id = id;
  }

  public addParent(vertex: EngineVertex): void {
    this.parents.push(vertex);
  }

  public getNextParent(): VertexOrNull {
    return this.parents[this.nextParent] ?? null;
  }

  public registerParentProcessed(): void {
    this.nextParent++;
  }

  public isMerge(): boolean {
    return this.parents.length > 1;
  }

  public addToBranch(branch: EngineBranch, x: number): void {
    if (this.onBranch === null) {
      this.onBranch = branch;
      this.x = x;
    }
  }

  public isNotOnBranch(): boolean {
    return this.onBranch === null;
  }

  public getBranch(): EngineBranch | null {
    return this.onBranch;
  }

  public getPoint(): GraphPoint {
    return { x: this.x, y: this.id };
  }

  public getNextPoint(): GraphPoint {
    return { x: this.nextX, y: this.id };
  }

  public getNextX(): number {
    return this.nextX;
  }

  public getPointConnectingTo(
    vertex: VertexOrNull,
    onBranch: EngineBranch,
  ): GraphPoint | null {
    const x = this.connections.findIndex(
      (conn) => conn.connectsTo === vertex && conn.onBranch === onBranch,
    );
    return x === -1 ? null : { x, y: this.id };
  }

  public registerUnavailablePoint(
    x: number,
    connectsToVertex: VertexOrNull,
    onBranch: EngineBranch,
  ): void {
    if (x === this.nextX) {
      this.nextX = x + 1;
      this.connections[x] = { connectsTo: connectsToVertex, onBranch };
    }
  }

  public getColour(): number {
    return this.onBranch !== null ? this.onBranch.getColour() : 0;
  }

  public setCurrent(): void {
    this.isCurrent = true;
  }

  public getIsCurrent(): boolean {
    return this.isCurrent;
  }
}

/**
 * The branch a merge vertex joins: its parent's branch when both vertices
 * already lie on branches, else null (a new branch is formed).
 */
function joinedBranch(
  vertex: EngineVertex,
  parent: VertexOrNull,
): EngineBranch | null {
  if (parent === null || parent.id === NULL_VERTEX_ID) return null;
  if (!vertex.isMerge() || vertex.isNotOnBranch()) return null;
  return parent.getBranch();
}

/** Places every commit of a child-before-parent list on lanes and branches. */
export class GraphLayoutEngine {
  readonly vertices: EngineVertex[];
  readonly branches: EngineBranch[] = [];
  private readonly availableColours: number[] = [];

  constructor(commits: readonly GitCommit[], headHash: string | null) {
    const lookup = new Map(
      commits.map((commit, index) => [commit.hash, index]),
    );
    this.vertices = commits.map((_, index) => new EngineVertex(index));
    const nullVertex = new EngineVertex(NULL_VERTEX_ID);
    commits.forEach((commit, index) => {
      const vertex = this.vertex(index);
      for (const parentHash of commit.parents) {
        const parentIndex = lookup.get(parentHash);
        // A parent outside the graph (shallow boundary) is the null vertex.
        vertex.addParent(
          parentIndex === undefined ? nullVertex : this.vertex(parentIndex),
        );
      }
    });
    const head = headHash === null ? undefined : lookup.get(headHash);
    if (head !== undefined) this.vertex(head).setCurrent();
  }

  /** The vertex of a commit index (every index of the list has one). */
  vertex(index: number): EngineVertex {
    const vertex = this.vertices[index];
    if (!vertex) throw new RangeError(`No graph vertex ${String(index)}`);
    return vertex;
  }

  /** Draw branches until every vertex is placed and every parent reached. */
  run(): void {
    let i = 0;
    while (i < this.vertices.length) {
      const current = this.vertex(i);
      if (current.getNextParent() !== null || current.isNotOnBranch()) {
        this.determinePath(i);
      } else {
        i++;
      }
    }
  }

  private availableColour(startAt: number): number {
    const free = this.availableColours.findIndex((end) => startAt > end);
    if (free !== -1) return free;
    this.availableColours.push(0);
    return this.availableColours.length - 1;
  }

  private determinePath(startAt: number): void {
    const vertex = this.vertex(startAt);
    const parentBranch = joinedBranch(vertex, vertex.getNextParent());
    if (parentBranch) this.joinParentBranch(startAt, parentBranch);
    else this.formBranch(startAt);
  }

  /** A merge between two vertices already on branches joins the parent's branch. */
  private joinParentBranch(startAt: number, parentBranch: EngineBranch): void {
    const vertex = this.vertex(startAt);
    const parentVertex = vertex.getNextParent();
    let last = vertex.getPoint();
    for (let i = startAt + 1; i < this.vertices.length; i++) {
      const current = this.vertex(i);
      const existing = current.getPointConnectingTo(parentVertex, parentBranch);
      const point = existing ?? current.getNextPoint();
      parentBranch.addLine(
        last,
        point,
        existing === null && current !== parentVertex ? last.x < point.x : true,
      );
      current.registerUnavailablePoint(point.x, parentVertex, parentBranch);
      last = point;
      if (existing !== null) {
        vertex.registerParentProcessed();
        return;
      }
    }
  }

  /** Form a new branch from a vertex down through its first parents. */
  private formBranch(startAt: number): void {
    const start = this.vertex(startAt);
    const walk: BranchWalk = {
      vertex: start,
      parent: start.getNextParent(),
      last: start.isNotOnBranch() ? start.getNextPoint() : start.getPoint(),
    };
    const branch = new EngineBranch(this.availableColour(startAt));
    start.addToBranch(branch, walk.last.x);
    start.registerUnavailablePoint(walk.last.x, start, branch);
    let i = startAt + 1;
    while (i < this.vertices.length && !this.step(walk, this.vertex(i), branch))
      i++;
    if (i === this.vertices.length && walk.parent?.id === NULL_VERTEX_ID) {
      // Vertex is the last in the graph, so no more branch can be formed to the parent
      walk.vertex.registerParentProcessed();
    }
    this.branches.push(branch);
    this.availableColours[branch.getColour()] = i;
  }

  /** Extend a branch over one vertex; true when the branch ends there. */
  private step(
    walk: BranchWalk,
    current: EngineVertex,
    branch: EngineBranch,
  ): boolean {
    const reached = walk.parent === current;
    const point =
      reached && !current.isNotOnBranch()
        ? current.getPoint()
        : current.getNextPoint();
    branch.addLine(walk.last, point, walk.last.x < point.x);
    current.registerUnavailablePoint(point.x, walk.parent, branch);
    walk.last = point;
    if (!reached) return false;
    // The parent of <vertex> has been reached, progress <vertex> and
    // <parentVertex> to continue building the branch
    walk.vertex.registerParentProcessed();
    const parentOnBranch = !current.isNotOnBranch();
    current.addToBranch(branch, point.x);
    walk.vertex = current;
    walk.parent = current.getNextParent();
    // There are no more parent vertices, or the parent was already on a branch
    return walk.parent === null || parentOnBranch;
  }
}
