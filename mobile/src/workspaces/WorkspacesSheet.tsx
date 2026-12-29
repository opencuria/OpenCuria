import React, { useMemo, useState } from "react";
import { Platform } from "react-native";
import { workspaceAllows } from "@opencuria/chat-core/workspaceAccess";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type {
  NativeFormEmptyState,
  NativeFormItemRow,
  NativeFormSection,
  NativeFormSwipeAction,
} from "../ui/NativeForm.types";
import { errorRows, loadErrorState } from "../ui/formStates";
import { NativeModal } from "../ui/NativeModal";
import { CaptureImageSheet } from "./CaptureImageSheet";
import { CreateWorkspaceSheet } from "./CreateWorkspaceSheet";
import { WorkspaceDetailSheet } from "./WorkspaceDetailSheet";
import {
  useWorkspaceCatalog,
  type WorkspaceCatalog,
} from "./useWorkspaceCatalog";
import {
  confirmRecreateWorkspace,
  confirmRemoveWorkspace,
  startWorkspace,
  stopWorkspace,
} from "./workspaceOperations";
import {
  availableImageUpdate,
  groupWorkspaces,
  workspaceMenuActions,
  workspaceState,
  workspaceStatus,
  workspaceSubtitle,
  workspaceSymbol,
  type WorkspaceState,
} from "./workspacePresentation";

/** Room for Android's "New workspace" button; iOS shows it in the navigation bar. */
const NEW_WORKSPACE_INSET = Platform.OS === "android" ? 88 : 0;

export interface WorkspacesSheetProps {
  visible: boolean;
  onClose: () => void;
  client: OpenCuriaClient;
  organizationId: string | null;
  workspaces: Workspace[];
  /** The first load of the workspaces is still running. */
  loading: boolean;
  /** Why the workspaces could not be loaded, until a load succeeds. */
  error: string | null;
  activeWorkspaceId: string | null;
  /** Open the workspace's chats (a new chat when it can take one). */
  onOpenWorkspace: (workspace: Workspace) => void;
  /** Reload workspaces from the server. */
  onRefresh: () => Promise<void>;
}

/** Whether a workspace is on its way out or gone. */
function isClosed(workspace: Workspace): boolean {
  return ["deleted", "pending_deletion", "deleting"].includes(workspace.status);
}

/**
 * Whether a workspace's chats can be opened (history stays readable when
 * stopped). Workspaces shared for previews only have none.
 */
function canOpen(workspace: Workspace): boolean {
  return !isClosed(workspace) && workspaceAllows(workspace, "use");
}

const STOP = {
  id: "stop",
  title: "Stop",
  symbol: "stop.fill",
  tone: "muted",
} as const;
const START = {
  id: "start",
  title: "Start",
  symbol: "play.fill",
  tone: "success",
} as const;
const REMOVE = {
  id: "remove",
  title: "Remove",
  symbol: "trash",
  destructive: true,
} as const;
const EDIT = {
  id: "details",
  title: "Edit",
  symbol: "pencil",
  tone: "muted",
} as const;
const DETAILS = {
  id: "details",
  title: "Details",
  symbol: "info.circle",
  tone: "muted",
} as const;

/** What the rows need besides their workspace. */
interface RowContext {
  activeWorkspaceId: string | null;
  open: (workspace: Workspace) => void;
  details: (workspaceId: string) => void;
  act: (workspace: Workspace, id: string) => void;
}

function swipes(workspace: Workspace, state: WorkspaceState) {
  const running = workspace.status === "running" && workspace.runner_online;
  const leading: NativeFormSwipeAction[] =
    running && state.actions.stop ? [STOP] : state.actions.start ? [START] : [];
  const details = workspaceAllows(workspace, "manage") ? EDIT : DETAILS;
  const trailing: NativeFormSwipeAction[] = [
    ...(state.actions.remove ? [REMOVE] : []),
    ...(workspace.status === "deleted" ? [] : [details]),
  ];
  return { leading, trailing };
}

/**
 * Tapping a row opens the workspace's chats; one shared for previews only
 * shows its details instead, as mobile has no previews.
 */
function rowPress(
  workspace: Workspace,
  context: RowContext,
): (() => void) | undefined {
  if (canOpen(workspace))
    return () => {
      context.open(workspace);
    };
  if (isClosed(workspace)) return undefined;
  return () => {
    context.details(workspace.id);
  };
}

function workspaceRow(
  workspace: Workspace,
  context: RowContext,
): NativeFormItemRow {
  const state = workspaceState(workspace);
  const subtitle = workspaceSubtitle(workspace, state);
  const { leading, trailing } = swipes(workspace, state);
  const onPress = rowPress(workspace, context);
  return {
    kind: "item",
    id: workspace.id,
    testID: `workspace-row-${workspace.id}`,
    title: workspace.name,
    subtitle: subtitle.text,
    subtitleTone: subtitle.tone,
    status: workspaceStatus(state.tone),
    symbol: workspaceSymbol(state.tone),
    tile: true,
    selected: workspace.id === context.activeWorkspaceId,
    busy: state.busy,
    // An update cannot start while the workspace is busy.
    badge:
      availableImageUpdate(workspace) && !state.busy ? "Update" : undefined,
    disabled: !onPress,
    onPress,
    onInfo:
      workspace.status === "deleted"
        ? undefined
        : () => {
            context.details(workspace.id);
          },
    infoLabel: `Details for ${workspace.name}`,
    actions: workspaceMenuActions(workspace, state, {
      canOpenChat: canOpen(workspace),
    }),
    leadingSwipe: leading,
    trailingSwipe: trailing,
    onAction: (id) => {
      context.act(workspace, id);
    },
  };
}

/** The list is empty: a failed load, no search result, or no workspace. */
function emptyState(
  { error, workspaces }: Pick<WorkspacesSheetProps, "error" | "workspaces">,
  query: string,
  retry: { run: () => void; busy: boolean },
  create: () => void,
): NativeFormEmptyState {
  if (error && !workspaces.length)
    return loadErrorState("workspaces", error, retry.run, retry.busy);
  if (query.trim())
    return {
      title: "No results",
      description: `Nothing matches “${query.trim()}”.`,
      symbol: "magnifyingglass",
    };
  return {
    title: "No workspaces yet",
    description: "Create a workspace to start working with an agent.",
    symbol: "server.rack",
    action: {
      title: "New workspace",
      symbol: "plus",
      onPress: create,
      testID: "empty-new-workspace",
    },
  };
}

/** The groups, below a failed refresh that kept the last list. */
function listSections(
  { error, workspaces }: Pick<WorkspacesSheetProps, "error" | "workspaces">,
  list: ReturnType<typeof useListState>,
  context: RowContext,
): NativeFormSection[] {
  return [
    ...(error && workspaces.length
      ? [
          {
            id: "error",
            rows: errorRows("workspaces", error, list.retry, list.retrying),
          },
        ]
      : []),
    ...list.groups.map((group) => ({
      id: group.id,
      title: group.title,
      rows: group.workspaces.map((item) => workspaceRow(item, context)),
    })),
  ];
}

/** Search, removed workspaces and retrying of the list. */
function useListState({
  workspaces,
  onRefresh,
  onOpenWorkspace,
}: WorkspacesSheetProps) {
  const [query, setQuery] = useState("");
  const [retrying, setRetrying] = useState(false);
  const [showRemoved, setShowRemoved] = useState(false);
  const groups = useMemo(
    () => groupWorkspaces(workspaces, { query, showRemoved }),
    [workspaces, query, showRemoved],
  );
  return {
    query,
    setQuery,
    retrying,
    showRemoved,
    groups,
    toggleRemoved: () => {
      setShowRemoved((value) => !value);
    },
    open: (workspace: Workspace) => {
      setQuery("");
      onOpenWorkspace(workspace);
    },
    retry: () => {
      setRetrying(true);
      void onRefresh().finally(() => {
        setRetrying(false);
      });
    },
  };
}

/** Which sheet is open above the list. */
function useWorkspaceSheets() {
  const [detailId, setDetailId] = useState<string | null>(null);
  const [captureId, setCaptureId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  return {
    detailId,
    setDetailId,
    captureId,
    setCaptureId,
    creating,
    setCreating,
  };
}

/** Starts, stops, resets or removes a workspace, or opens a sheet for it. */
function workspaceAction(
  props: WorkspacesSheetProps,
  sheets: ReturnType<typeof useWorkspaceSheets>,
  open: (workspace: Workspace) => void,
): (workspace: Workspace, id: string) => void {
  const { client, onRefresh } = props;
  const changed = (ok: boolean) => {
    if (ok) void onRefresh();
  };
  const actions: Readonly<Record<string, (workspace: Workspace) => void>> = {
    open,
    details: (workspace) => {
      sheets.setDetailId(workspace.id);
    },
    start: (workspace) => void startWorkspace(client, workspace).then(changed),
    stop: (workspace) => void stopWorkspace(client, workspace).then(changed),
    capture: (workspace) => {
      sheets.setCaptureId(workspace.id);
    },
    reset: (workspace) =>
      void confirmRecreateWorkspace(client, workspace).then(changed),
    remove: (workspace) =>
      void confirmRemoveWorkspace(client, workspace).then(changed),
  };
  return (workspace, id) => {
    actions[id]?.(workspace);
  };
}

/**
 * All workspaces of the organization: search, status groups, swipe and
 * context actions, and the sheets to create, edit and capture workspaces.
 */
export function WorkspacesSheet(
  props: WorkspacesSheetProps,
): React.JSX.Element | null {
  const { visible, client, workspaces, onRefresh } = props;
  const list = useListState(props);
  const { query, open } = list;
  const sheets = useWorkspaceSheets();
  const catalog = useWorkspaceCatalog(client, visible);
  if (!visible) return null;

  const create = () => {
    sheets.setCreating(true);
  };
  const context: RowContext = {
    activeWorkspaceId: props.activeWorkspaceId,
    open,
    details: sheets.setDetailId,
    act: workspaceAction(props, sheets, open),
  };
  const sections = listSections(props, list, context);
  const hasRemoved = workspaces.some((item) => item.status === "deleted");

  return (
    <NativeModal
      visible
      onClose={props.onClose}
      title="Workspaces"
      largeTitle
      search={{
        value: query,
        onChange: list.setQuery,
        placeholder: "Search workspaces",
      }}
      primaryAction={{
        title: "New workspace",
        symbol: "plus",
        onPress: create,
        testID: "new-workspace",
      }}
      {...(hasRemoved
        ? {
            actions: [
              {
                id: "removed",
                title: "Show removed workspaces",
                selected: list.showRemoved,
              },
            ],
          }
        : {})}
      onAction={(id) => {
        if (id === "removed") list.toggleRemoved();
      }}
      testID="workspace-picker-sheet"
      form={{
        sections,
        loading: props.loading && !workspaces.length,
        onRefresh: async () => {
          await Promise.allSettled([onRefresh(), catalog.reload()]);
        },
        empty: emptyState(
          props,
          query,
          { run: list.retry, busy: list.retrying },
          create,
        ),
        contentInsetBottom: NEW_WORKSPACE_INSET,
        testID: "workspace-list",
      }}
    >
      <WorkspaceSheets
        {...props}
        sheets={sheets}
        catalog={catalog}
        open={open}
      />
    </NativeModal>
  );
}

function WorkspaceSheets({
  client,
  organizationId,
  workspaces,
  onRefresh,
  sheets,
  catalog,
  open,
}: WorkspacesSheetProps & {
  sheets: ReturnType<typeof useWorkspaceSheets>;
  catalog: WorkspaceCatalog;
  open: (workspace: Workspace) => void;
}): React.JSX.Element {
  const detail = workspaces.find((item) => item.id === sheets.detailId) ?? null;
  const capturing =
    workspaces.find((item) => item.id === sheets.captureId) ?? null;
  return (
    <>
      <WorkspaceDetailSheet
        workspace={detail}
        client={client}
        catalog={catalog}
        organizationId={organizationId}
        canOpenChat={Boolean(detail && canOpen(detail))}
        onClose={() => {
          sheets.setDetailId(null);
        }}
        onOpenChat={(workspace) => {
          sheets.setDetailId(null);
          open(workspace);
        }}
        onChanged={onRefresh}
      />
      <CreateWorkspaceSheet
        visible={sheets.creating}
        client={client}
        catalog={catalog}
        organizationId={organizationId}
        onClose={() => {
          sheets.setCreating(false);
        }}
        onCreated={async () => {
          sheets.setCreating(false);
          await onRefresh();
        }}
      />
      <CaptureImageSheet
        workspace={capturing}
        client={client}
        catalog={catalog}
        onClose={() => {
          sheets.setCaptureId(null);
        }}
        onCaptured={async () => {
          await Promise.allSettled([onRefresh(), catalog.reload()]);
        }}
      />
    </>
  );
}
