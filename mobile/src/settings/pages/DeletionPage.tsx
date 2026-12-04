import React from "react";
import {
  DELETION_TARGET_LABELS,
  REQUESTABLE_DELETION_PHASES,
  deletionPhaseLabel,
  isDeletionTargetKind,
} from "@opencuria/chat-core/deletionRequests";
import type {
  DeletionGraph,
  DeletionRequest,
  DeletionTarget,
} from "@opencuria/client/types/runners";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../ui/NativeForm.types";
import { errorRows } from "../../ui/formStates";
import { route } from "../routes";
import { useSettings } from "../SettingsContext";
import { SettingsPage } from "../SettingsPage";
import {
  useDeletionActions,
  useDeletionLookup,
  type DeletionActions,
  type DeletionLookup,
} from "./useDeletion";

/**
 * Route of the deletion page for an image version, captured image, runner
 * build or image definition; `name` labels it.
 */
export function deletionRoute(target: DeletionTarget, name = ""): string {
  return route(
    "deletion",
    target.target_type,
    target.target_id,
    encodeURIComponent(name),
  );
}

/** Parses the argument of a `deletion:` route. */
export function parseDeletionRoute(
  argument: string,
): { target: DeletionTarget; name: string } | null {
  const [type, id, ...name] = argument.split(":");
  if (!type || !id || !isDeletionTargetKind(type)) return null;
  return {
    target: { target_type: type, target_id: id },
    name: decodeURIComponent(name.join(":")),
  };
}

/** Who owns a listed image or workspace. */
function ownerName(entry: {
  owner_label: string;
  owner_id: string | null;
}): string {
  return entry.owner_label || (entry.owner_id ?? "unknown owner");
}

function targetSection(
  target: DeletionTarget,
  name: string,
): NativeFormSection {
  return {
    id: "target",
    footer:
      "Ordinary deletion stores intent now and waits until no workspace uses it. It does not delete dependent workspaces.",
    rows: [
      {
        kind: "value",
        id: "target-name",
        label: name || "Target",
        value: DELETION_TARGET_LABELS[target.target_type],
      },
    ],
  };
}

function pendingSection(
  request: DeletionRequest,
  { busy, cancel }: DeletionActions,
): NativeFormSection {
  return {
    id: "pending",
    title: "Pending request",
    footer: request.diagnostic || undefined,
    rows: [
      {
        kind: "value",
        id: "phase",
        label: request.mode === "force" ? "Permanent deletion" : "Deletion",
        value: deletionPhaseLabel(request.phase),
      },
      ...(request.can_cancel
        ? [
            {
              kind: "button" as const,
              id: "cancel-request",
              title: "Cancel pending request",
              symbol: "xmark.circle.fill" as const,
              busy: busy === "cancel",
              disabled: Boolean(busy),
              onPress: () => {
                cancel(request);
              },
            },
          ]
        : []),
    ],
  };
}

/** Everything the forced deletion removes: counts, images, workspaces, blockers. */
function previewRows(graph: DeletionGraph): NativeFormRow[] {
  return [
    {
      kind: "value",
      id: "counts",
      label: "Removes",
      value: `${String(graph.counts.images)} images · ${String(graph.counts.workspaces)} workspaces`,
    },
    ...graph.images.map(
      (image): NativeFormRow => ({
        kind: "value",
        id: `image-${image.id}`,
        label: image.name,
        value: `Image · ${ownerName(image)}`,
      }),
    ),
    // Only the owner gets a workspace name; others show by owner.
    ...graph.workspaces.map(
      (workspace): NativeFormRow => ({
        kind: "value",
        id: `workspace-${workspace.id}`,
        label: workspace.name || "Workspace",
        value: `Workspace · ${ownerName(workspace)}`,
      }),
    ),
    ...graph.blockers.map(
      (blocker, index): NativeFormRow => ({
        kind: "note",
        id: `blocker-${String(index)}`,
        text: blocker,
        tone: "danger",
      }),
    ),
  ];
}

function forceSection(
  graph: DeletionGraph,
  lookup: DeletionLookup,
  { busy, requestForce }: DeletionActions,
): NativeFormSection {
  const blocked = graph.blockers.length > 0;
  return {
    id: "force",
    title: "Force deletion",
    footer:
      "All listed images and workspaces will be permanently removed, including other owners' data.",
    footerTone: "danger",
    rows: [
      ...previewRows(graph),
      {
        kind: "toggle",
        id: "approve",
        label: "Approve permanent deletion of exactly this preview",
        value: lookup.approved,
        disabled: blocked || Boolean(busy),
        onChange: lookup.setApproved,
      },
      {
        kind: "button",
        id: "revalidate",
        title: "Revalidate preview",
        symbol: "arrow.clockwise",
        disabled: Boolean(busy),
        onPress: () => void lookup.revalidate(),
      },
      {
        kind: "button",
        id: "force-delete",
        title: "Delete permanently",
        symbol: "trash",
        destructive: true,
        busy: busy === "force",
        disabled: !lookup.approved || blocked || Boolean(busy),
        onPress: () => {
          requestForce(graph);
        },
      },
    ],
  };
}

function deletionSections(
  name: string,
  lookup: DeletionLookup,
  actions: DeletionActions,
  isAdmin: boolean,
): NativeFormSection[] {
  const { request, error, graph } = lookup;
  return [
    targetSection(lookup.target, name),
    ...(request ? [pendingSection(request, actions)] : []),
    ...(error
      ? [
          {
            id: "error",
            rows: errorRows(
              "deletion",
              error,
              () => void lookup.load(),
              lookup.loading,
            ),
          },
        ]
      : []),
    ...(isAdmin && graph ? [forceSection(graph, lookup, actions)] : []),
  ];
}

/**
 * Requests deletion as the webapp does: deferred by default, which waits
 * until nothing uses the target; admins can review a forced deletion of
 * exactly the previewed images and workspaces. Pending requests can be
 * cancelled. Pages listing the target reload afterwards.
 */
export function DeletionPage({
  target,
  name,
}: {
  target: DeletionTarget;
  name: string;
}): React.JSX.Element {
  const { isAdmin } = useSettings();
  const lookup = useDeletionLookup(target.target_type, target.target_id);
  const actions = useDeletionActions(lookup);
  const { request } = lookup;
  const { busy } = actions;
  return (
    <SettingsPage
      title="Request deletion"
      sections={deletionSections(name, lookup, actions, isAdmin)}
      loading={lookup.loading}
      primaryAction={
        request && !REQUESTABLE_DELETION_PHASES.has(request.phase)
          ? undefined
          : {
              title: "Request",
              onPress: actions.requestDeferred,
              busy: busy === "deferred",
              // A pending request may exist until the lookup succeeds.
              disabled: Boolean(busy) || !lookup.known,
              testID: "request-deletion",
            }
      }
      testID="settings-deletion"
    />
  );
}
