import { useEffect, useMemo, useSyncExternalStore } from "react";
import type { ProjectEntry } from "./fileTree";
import {
  FileTreeStore,
  type FileRequests,
  type FileTreeState,
} from "./fileTreeStore";

export interface FileTreeEntries {
  entries: readonly ProjectEntry[];
  expandedPaths: ReadonlySet<string>;
  setExpandedPaths: (
    update: (current: ReadonlySet<string>) => ReadonlySet<string>,
  ) => void;
  loadingDirectories: ReadonlySet<string>;
  loadDirectory: (path: string, retry?: boolean) => void;
  error: string | null;
  isPending: boolean;
  isRefreshing: boolean;
  refresh: () => void;
  searchResultPaths: ReadonlySet<string> | null;
  searchTruncated: boolean;
  selectedPath: string | null;
  selectPath: (path: string | null) => void;
}

/** The first listing error, the root's first. */
function listingError(errors: ReadonlyMap<string, string>): string | null {
  return errors.get("") ?? errors.values().next().value ?? null;
}

/** What the tree shows: search matches while searching, else the listings. */
function treeView(state: FileTreeState, query: string) {
  const { search } = state;
  if (query)
    return {
      error: search?.error ?? null,
      isPending: search?.query !== query,
      searchTruncated: search?.truncated === true,
    };
  return {
    error: listingError(state.errors),
    isPending: !state.listings.has("") && !state.errors.has(""),
    searchTruncated: false,
  };
}

/**
 * Lazily listed workspace tree: the root on first use, every other directory
 * when it is expanded. A non-empty query switches to the runner's file search
 * and shows matches with their folders. Another workspace starts over.
 */
export function useFileTreeEntries({
  client,
  workspaceId,
  searchQuery,
  enabled,
}: {
  client: { files: FileRequests };
  workspaceId: string;
  searchQuery: string;
  enabled: boolean;
}): FileTreeEntries {
  const store = useMemo(
    () => new FileTreeStore(client.files, workspaceId),
    [client, workspaceId],
  );
  const state = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  );
  const listed = state.listings.size;
  useEffect(() => {
    if (enabled) store.loadDirectory("");
  }, [enabled, store, listed]);

  const query = searchQuery.trim();
  useEffect(() => {
    if (query && enabled) return store.search(query);
    store.clearSearch();
    return undefined;
  }, [store, enabled, query]);

  const { search, listings } = state;
  const entries = useMemo(() => {
    if (query)
      return (search?.paths ?? []).map(
        (path): ProjectEntry => ({ path, kind: "file" }),
      );
    return [...listings.values()].flat();
  }, [listings, search, query]);
  const searchResultPaths = useMemo(
    () => (query ? new Set(search?.paths ?? []) : null),
    [search, query],
  );
  return {
    ...treeView(state, query),
    entries,
    expandedPaths: state.expanded,
    setExpandedPaths: store.setExpanded,
    loadingDirectories: state.loading,
    loadDirectory: store.loadDirectory,
    isRefreshing: state.refreshing,
    refresh: store.refresh,
    searchResultPaths,
    selectedPath: state.selected,
    selectPath: store.select,
  };
}
