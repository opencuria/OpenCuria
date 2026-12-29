import type React from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Alert } from "react-native";
import {
  DONE_DELETION_PHASES,
  activeDeletionRequest,
} from "@opencuria/chat-core/deletionRequests";
import type {
  DeletionGraph,
  DeletionRequest,
  DeletionTarget,
} from "@opencuria/client/types/runners";
import { errorMessage } from "@opencuria/client/failures";
import { useSettings } from "../SettingsContext";
import { showSuccess } from "../feedback";

/** What the deletion page knows about its target. */
export interface DeletionLookup {
  target: DeletionTarget;
  /** The pending request, `null` without one. */
  request: DeletionRequest | null;
  /** The pending request of the target has been looked up. */
  known: boolean;
  /** The forced deletion's preview (admins). */
  graph: DeletionGraph | null;
  approved: boolean;
  setApproved: (approved: boolean) => void;
  error: string | null;
  loading: boolean;
  /** Looks up a pending request and the preview again. */
  load: () => Promise<void>;
  /** Previews the forced deletion again; shows why it failed. */
  revalidate: () => Promise<void>;
}

/**
 * The current lookup's number: closing the page or looking up for another
 * client, role or target counts it up, so older results are dropped.
 */
type LookupRun = React.RefObject<number>;

/** The forced deletion's preview of a target (admins only). */
function usePreview(target: DeletionTarget, run: LookupRun) {
  const { client, isAdmin } = useSettings();
  const [graph, setGraph] = useState<DeletionGraph | null>(null);
  const [approved, setApproved] = useState(false);
  /** Loads the preview; returns why it failed. */
  const preview = useCallback(async (): Promise<string | null> => {
    if (!isAdmin) return null;
    const started = run.current;
    try {
      const next = await client.deletions.preview(target);
      if (run.current === started) setGraph(next);
      return null;
    } catch (cause) {
      if (run.current === started) setGraph(null);
      return errorMessage(cause, "Could not preview this deletion.");
    }
  }, [client, isAdmin, target, run]);
  return { graph, approved, setApproved, preview };
}

/**
 * Looks up the pending request and (for admins) the forced deletion's
 * preview of a target, again whenever the client, the role or the target
 * changes (loading, nothing approved, like `load`); results of an older
 * lookup or of a closed page are dropped.
 */
export function useDeletionLookup(
  targetType: DeletionTarget["target_type"],
  targetId: string,
): DeletionLookup & {
  setRequest: (request: DeletionRequest | null) => void;
  setError: (error: string | null) => void;
} {
  const { client, isAdmin } = useSettings();
  const target = useMemo<DeletionTarget>(
    () => ({ target_type: targetType, target_id: targetId }),
    [targetType, targetId],
  );
  const [request, setRequest] = useState<DeletionRequest | null>(null);
  const [known, setKnown] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const run = useRef(0);
  const { graph, approved, setApproved, preview } = usePreview(target, run);

  // Another client, role or target: the lookup starts over (adjusted while
  // rendering, so the page never shows the old target's result as loaded).
  const [lookedUp, setLookedUp] = useState({ client, isAdmin, target });
  if (
    lookedUp.client !== client ||
    lookedUp.isAdmin !== isAdmin ||
    lookedUp.target !== target
  ) {
    setLookedUp({ client, isAdmin, target });
    setLoading(true);
    setApproved(false);
  }

  const lookUpRequest = useCallback(() => {
    const started = run.current;
    return client.deletions.list().then(
      (requests) => {
        if (run.current !== started) return null;
        setRequest(activeDeletionRequest(requests, target));
        setKnown(true);
        return null;
      },
      (cause: unknown) =>
        errorMessage(cause, "Could not load deletion requests."),
    );
  }, [client, target]);

  const fetchAll = useCallback(async () => {
    const started = run.current;
    const problems = await Promise.all([lookUpRequest(), preview()]);
    if (run.current !== started) return;
    setError(problems[0] ?? problems[1]);
    setLoading(false);
  }, [lookUpRequest, preview]);

  useEffect(() => {
    void fetchAll();
    return () => {
      run.current += 1;
    };
  }, [fetchAll]);

  const load = useCallback(() => {
    setLoading(true);
    setApproved(false);
    return fetchAll();
  }, [fetchAll, setApproved]);
  const revalidate = useCallback(async () => {
    setApproved(false);
    const started = run.current;
    const problem = await preview();
    if (problem && run.current === started) setError(problem);
  }, [preview, setApproved]);

  return {
    target,
    request,
    setRequest,
    known,
    graph,
    approved,
    setApproved,
    error,
    setError,
    loading,
    load,
    revalidate,
  };
}

/** The deletion page's requests: deferred, forced and cancelling one. */
export interface DeletionActions {
  /** The action in flight: "deferred", "force" or "cancel". */
  busy: string | null;
  requestDeferred: () => void;
  /** Asks before deleting exactly the previewed graph permanently. */
  requestForce: (graph: DeletionGraph) => void;
  cancel: (pending: DeletionRequest) => void;
}

/** Runs the requests of the deletion page; listing pages reload afterwards. */
export function useDeletionActions(
  lookup: ReturnType<typeof useDeletionLookup>,
): DeletionActions {
  const { client, resources } = useSettings();
  const [busy, setBusy] = useState<string | null>(null);
  const { target, setRequest, setError, revalidate } = lookup;

  const run = async (
    id: string,
    action: () => Promise<DeletionRequest>,
    success: string,
  ) => {
    setBusy(id);
    setError(null);
    try {
      const result = await action();
      setRequest(DONE_DELETION_PHASES.has(result.phase) ? null : result);
      // Lists of images, definitions and runners show the new state.
      resources.invalidate("");
      showSuccess(success);
      if (result.phase === "reconfirmation_required") await revalidate();
    } catch (cause) {
      setError(errorMessage(cause, "The deletion request failed."));
      if (id === "force") await revalidate();
    } finally {
      setBusy(null);
    }
  };

  const requestDeferred = () => {
    void run(
      "deferred",
      () => client.deletions.request(target, "deferred"),
      "Deletion requested",
    );
  };
  const requestForce = (graph: DeletionGraph) => {
    Alert.alert(
      "Delete permanently?",
      `${String(graph.counts.images)} images and ${String(graph.counts.workspaces)} workspaces will be removed, including other owners' data. This cannot be undone.`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Delete permanently",
          style: "destructive",
          onPress: () => {
            void run(
              "force",
              () =>
                client.deletions.request(target, "force", graph.fingerprint),
              "Permanent deletion requested",
            );
          },
        },
      ],
    );
  };
  const cancel = (pending: DeletionRequest) => {
    void run(
      "cancel",
      () => client.deletions.cancel(pending.id),
      "Deletion request cancelled",
    );
  };
  return { busy, requestDeferred, requestForce, cancel };
}
