// Behaviour adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-highlights/LICENSE.
import type { OpenCuriaClient } from "@opencuria/client/client";
import { errorMessage } from "@opencuria/client/failures";
import { ExternalStore } from "../../state/externalStore";
import type { ProjectEntry } from "./fileTree";

const WORKSPACE_ROOT = "/workspace";
const SEARCH_DEBOUNCE_MS = 200;

/** Workspace-relative path (no leading slash) of an absolute workspace path. */
function relativeWorkspacePath(path: string): string | null {
  if (path === WORKSPACE_ROOT) return "";
  if (!path.startsWith(`${WORKSPACE_ROOT}/`)) return null;
  return path.slice(WORKSPACE_ROOT.length + 1).replace(/\/+$/, "");
}

export function absoluteWorkspacePath(relative: string): string {
  return relative ? `${WORKSPACE_ROOT}/${relative}` : WORKSPACE_ROOT;
}

/** The listing and search requests of the realtime file API. */
export type FileRequests = Pick<
  OpenCuriaClient["files"],
  "listFiles" | "findFiles"
>;

type Listing = Awaited<ReturnType<FileRequests["listFiles"]>>;

interface SearchResult {
  query: string;
  paths: string[];
  truncated: boolean;
  error: string | null;
}

export interface FileTreeState {
  listings: ReadonlyMap<string, ProjectEntry[]>;
  loading: ReadonlySet<string>;
  errors: ReadonlyMap<string, string>;
  expanded: ReadonlySet<string>;
  selected: string | null;
  refreshing: boolean;
  search: SearchResult | null;
}

/** A directory's children; a listing error throws. */
function children(result: Listing): ProjectEntry[] {
  if (result.error) throw new Error(result.error);
  return result.entries.flatMap((entry): ProjectEntry[] => {
    const relative = relativeWorkspacePath(entry.path);
    if (!relative) return [];
    return [
      {
        path: relative,
        kind: entry.type === "directory" ? "directory" : "file",
      },
    ];
  });
}

function without<T>(items: ReadonlySet<T>, item: T): ReadonlySet<T> {
  const next = new Set(items);
  next.delete(item);
  return next;
}

function withoutKey<T>(
  items: ReadonlyMap<string, T>,
  key: string,
): ReadonlyMap<string, T> {
  if (!items.has(key)) return items;
  const next = new Map(items);
  next.delete(key);
  return next;
}

/** Every ancestor directory of `path` ("a/b/c" → "a", "a/b"). */
function ancestors(path: string): string[] {
  const parts = path.split("/");
  return parts
    .slice(1)
    .map((_part, index) => parts.slice(0, index + 1).join("/"));
}

/**
 * The lazily listed tree of one workspace, read by React as an external
 * store: the root on first use, every other directory when it is expanded,
 * and the runner's file search. Answers to requests made before a refresh
 * are dropped.
 */
export class FileTreeStore extends ExternalStore<FileTreeState> {
  private generation = 0;
  private requested = new Set<string>();

  constructor(
    private readonly files: FileRequests,
    private readonly workspaceId: string,
  ) {
    super({
      listings: new Map(),
      loading: new Set(),
      errors: new Map(),
      expanded: new Set(),
      selected: null,
      refreshing: false,
      search: null,
    });
  }

  /** Lists a directory once (again with `retry`). */
  readonly loadDirectory = (path: string, retry = false): void => {
    if (!retry && this.requested.has(path)) return;
    this.requested.add(path);
    const generation = this.generation;
    const state = this.getSnapshot();
    this.set({ loading: new Set(state.loading).add(path) });
    void this.list(path).then((result) => {
      if (generation !== this.generation) return;
      this.applyListing(path, result);
    });
  };

  /** Lists the root and every expanded directory again. */
  readonly refresh = (): void => {
    this.generation += 1;
    this.requested = new Set();
    this.set({ errors: new Map(), loading: new Set(), refreshing: true });
    const generation = this.generation;
    const directories = ["", ...this.getSnapshot().expanded];
    void Promise.all(directories.map((path) => this.list(path))).then(
      (results) => {
        if (generation !== this.generation) return;
        this.applyRefresh(directories, results);
      },
    );
  };

  readonly setExpanded = (
    update: (current: ReadonlySet<string>) => ReadonlySet<string>,
  ): void => {
    this.set({ expanded: update(this.getSnapshot().expanded) });
  };

  /** Selects a file and reveals it: every ancestor directory expands. */
  readonly select = (path: string | null): void => {
    if (!path) {
      this.set({ selected: null });
      return;
    }
    const current = this.getSnapshot().expanded;
    const expanded = new Set([...current, ...ancestors(path)]);
    this.set({
      selected: path,
      expanded: expanded.size === current.size ? current : expanded,
    });
  };

  /** Searches after a pause in typing; the returned function cancels it. */
  search(query: string): () => void {
    const generation = this.generation;
    let live = true;
    const timer = setTimeout(() => {
      void this.find(query).then((search) => {
        if (live && generation === this.generation) this.set({ search });
      });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }

  clearSearch(): void {
    if (this.getSnapshot().search !== null) this.set({ search: null });
  }

  /** A directory's children or the error message of its listing. */
  private async list(path: string): Promise<ProjectEntry[] | string> {
    try {
      const result = await this.files.listFiles(
        this.workspaceId,
        absoluteWorkspacePath(path),
      );
      return children(result);
    } catch (error) {
      return errorMessage(error, "Could not list files");
    }
  }

  private async find(query: string): Promise<SearchResult> {
    try {
      const result = await this.files.findFiles(this.workspaceId, query);
      if (result.error) throw new Error(result.error);
      return {
        query,
        paths: result.paths
          .flatMap((path) => relativeWorkspacePath(path) ?? [])
          .filter(Boolean),
        truncated: result.truncated,
        error: null,
      };
    } catch (error) {
      return {
        query,
        paths: [],
        truncated: false,
        error: errorMessage(error, "Search failed"),
      };
    }
  }

  private applyListing(path: string, result: ProjectEntry[] | string): void {
    const state = this.getSnapshot();
    const loading = without(state.loading, path);
    if (typeof result === "string") {
      this.requested.delete(path);
      this.set({ loading, errors: new Map(state.errors).set(path, result) });
      return;
    }
    this.set({
      loading,
      listings: new Map(state.listings).set(path, result),
      errors: withoutKey(state.errors, path),
    });
  }

  private applyRefresh(
    directories: string[],
    results: (ProjectEntry[] | string)[],
  ): void {
    const listings = new Map<string, ProjectEntry[]>();
    const errors = new Map<string, string>();
    directories.forEach((path, index) => {
      const result = results[index];
      if (typeof result === "string") errors.set(path, result);
      else if (result) {
        this.requested.add(path);
        listings.set(path, result);
      }
    });
    this.set({ listings, errors, refreshing: false });
  }
}
