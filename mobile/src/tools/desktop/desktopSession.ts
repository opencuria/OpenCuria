import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { AppState } from "react-native";
import { randomUUID } from "expo-crypto";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { desktopViewerTransport } from "@opencuria/client/desktop";
import {
  createDesktopViewerCoordinator,
  type DesktopStatus,
  type DesktopViewerCoordinator,
  type DesktopViewerSnapshot,
} from "@opencuria/chat-core/desktopViewer";
import { computerUseRunId } from "@opencuria/chat-core/desktopSurface";

const coordinators = new WeakMap<OpenCuriaClient, DesktopViewerCoordinator>();

/**
 * One viewer identity per signed-in client, shared by every desktop panel.
 * Lease rules are the webapp's (`@opencuria/chat-core/desktopViewer`).
 */
function desktopViewerCoordinator(
  client: OpenCuriaClient,
): DesktopViewerCoordinator {
  let coordinator = coordinators.get(client);
  if (!coordinator) {
    coordinator = createDesktopViewerCoordinator({
      transport: desktopViewerTransport(() => client.desktop),
      viewerClientId: randomUUID(),
    });
    coordinators.set(client, coordinator);
  }
  return coordinator;
}

export interface DesktopViewerState {
  coordinator: DesktopViewerCoordinator;
  snapshot: DesktopViewerSnapshot;
  /** Computer Use drives the desktop; people watch unless they take control. */
  computerUseActive: boolean;
  /** A user controls the desktop input; agents' desktop actions wait. */
  userControl: boolean;
  /** This viewer controls the desktop input. */
  ownControl: boolean;
  /** Takes the input for this viewer; agents wait until it is given back. */
  takeControl: () => Promise<void>;
  /** Gives the input back to agents. */
  releaseControl: () => Promise<void>;
  /** Taking or giving back control is in progress. */
  controlBusy: boolean;
}

/** Who controls the desktop input: some user, and this viewer. */
interface DesktopControl {
  user: boolean;
  own: boolean;
}

function computerUseRuns(status: DesktopStatus | null): ReadonlySet<string> {
  return new Set(status?.computer_use_active ? ["active"] : []);
}

function controlOf(status: DesktopStatus | null): DesktopControl {
  return {
    user: status?.user_control ?? false,
    own: status?.own_control ?? false,
  };
}

/**
 * The Computer Use runs driving the desktop: each status snapshot is
 * authoritative, as on the web; realtime events add and remove runs.
 */
function useComputerUseRuns(snapshot: DesktopViewerSnapshot) {
  const [runs, setRuns] = useState(() => computerUseRuns(snapshot.status));
  const [seenStatus, setSeenStatus] = useState(snapshot.status);
  if (snapshot.status && seenStatus !== snapshot.status) {
    setSeenStatus(snapshot.status);
    setRuns(computerUseRuns(snapshot.status));
  }
  return [runs, setRuns] as const;
}

/**
 * Who controls the input: each change the status reports applies (none
 * without a status); take and give-back responses and control events set it
 * in between. Snapshots copy the status on every change, so an unchanged
 * report never undoes them.
 */
function useDesktopControl(status: DesktopStatus | null) {
  const reported = controlOf(status);
  const [control, setControl] = useState(reported);
  const [seen, setSeen] = useState(reported);
  if (reported.user !== seen.user || reported.own !== seen.own) {
    setSeen(reported);
    setControl(reported);
  }
  return [control, setControl] as const;
}

type SetRuns = ReturnType<typeof useComputerUseRuns>[1];
type SetControl = ReturnType<typeof useDesktopControl>[1];

/** Desktop, control and Computer Use events of the workspace. */
function followDesktopEvents(
  client: OpenCuriaClient,
  coordinator: DesktopViewerCoordinator,
  workspaceId: string,
  { setRuns, setControl }: { setRuns: SetRuns; setControl: SetControl },
): () => void {
  const realtime = client.realtime;
  const refresh = (event: { workspace_id: string }) => {
    if (event.workspace_id === workspaceId)
      void coordinator.refresh(workspaceId);
  };
  const cleanups = [
    realtime.subscribeWorkspace(workspaceId),
    realtime.on("desktop:started", refresh),
    realtime.on("desktop:stopped", refresh),
    realtime.on("desktop:viewer_released", refresh),
    // Whether this viewer holds the input comes with the next status.
    realtime.on("desktop:control", (event) => {
      if (event.workspace_id !== workspaceId) return;
      setControl((current) => ({
        user: event.user_control,
        own: event.user_control && current.own,
      }));
      refresh(event);
    }),
    realtime.on("harness.subtask_started", (event) => {
      if (event.workspace_id !== workspaceId) return;
      const runId = computerUseRunId(event);
      if (runId) setRuns((current) => new Set([...current, runId]));
    }),
    realtime.on("harness.subtask_finished", (event) => {
      if (event.workspace_id !== workspaceId) return;
      const runId = computerUseRunId(event);
      if (!runId) return;
      setRuns((current) => {
        const next = new Set(current);
        next.delete(runId);
        next.delete("active");
        return next;
      });
    }),
  ];
  return () => {
    for (const cleanup of cleanups) cleanup();
  };
}

/**
 * Taking the desktop input for this viewer and giving it back, one request
 * at a time. Agents never stop: their desktop actions wait meanwhile.
 */
function useControlActions(
  client: OpenCuriaClient,
  coordinator: DesktopViewerCoordinator,
  workspaceId: string,
  setControl: SetControl,
) {
  const [busy, setBusy] = useState(false);
  const request = async (take: boolean) => {
    if (busy) return;
    setBusy(true);
    try {
      const viewer = coordinator.viewerClientId;
      const result = take
        ? await client.desktop.takeControl(workspaceId, viewer)
        : await client.desktop.releaseControl(workspaceId, viewer);
      // Someone else may hold it; the status then names that.
      setControl({ user: result.user_control, own: result.own_control });
    } finally {
      setBusy(false);
    }
  };
  return {
    takeControl: () => request(true),
    releaseControl: () => request(false),
    controlBusy: busy,
  };
}

/**
 * The app, the server or the runner was away: the lease may have expired, its
 * events are gone, and a start may have got no answer.
 */
export function resumeDesktop(
  coordinator: DesktopViewerCoordinator,
  workspaceId: string,
): void {
  if (coordinator.session(workspaceId).wanted)
    void coordinator.resume(workspaceId);
}

/** The viewer intent is held while mounted; showing the panel starts it. */
function useViewerIntent(
  coordinator: DesktopViewerCoordinator,
  workspaceId: string,
  active: boolean,
): void {
  useEffect(() => {
    const owner = {};
    coordinator.retain(workspaceId, owner);
    return () => {
      void coordinator.release(workspaceId, owner);
    };
  }, [coordinator, workspaceId]);

  useEffect(() => {
    if (active) void coordinator.acquire(workspaceId);
  }, [active, coordinator, workspaceId]);

  // Timers pause in the background.
  useEffect(() => {
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "active") resumeDesktop(coordinator, workspaceId);
    });
    return () => {
      subscription.remove();
    };
  }, [coordinator, workspaceId]);
}

/**
 * Holds this client's viewer intent while the panel is mounted, starts the
 * desktop once the panel is shown and follows desktop, control and Computer
 * Use events of the workspace. The lease ends (after the shared grace
 * period) when the panel unmounts, i.e. when the tools sheet closes; the
 * server then gives a control this viewer held back to agents.
 */
export function useDesktopViewer(
  client: OpenCuriaClient,
  workspaceId: string,
  active: boolean,
): DesktopViewerState {
  const coordinator = useMemo(() => desktopViewerCoordinator(client), [client]);
  const snapshot = useSyncExternalStore(
    (listener) => coordinator.subscribe(workspaceId, listener),
    () => coordinator.snapshot(workspaceId),
  );
  const [runs, setRuns] = useComputerUseRuns(snapshot);
  const [control, setControl] = useDesktopControl(snapshot.status);
  useViewerIntent(coordinator, workspaceId, active);
  useEffect(
    () =>
      followDesktopEvents(client, coordinator, workspaceId, {
        setRuns,
        setControl,
      }),
    [client, coordinator, workspaceId, setRuns, setControl],
  );
  const actions = useControlActions(
    client,
    coordinator,
    workspaceId,
    setControl,
  );
  return {
    coordinator,
    snapshot,
    computerUseActive: runs.size > 0,
    userControl: control.user,
    ownControl: control.own,
    ...actions,
  };
}
