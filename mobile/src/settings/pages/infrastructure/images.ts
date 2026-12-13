import type { ImageStatusTone } from "@opencuria/chat-core/imageDefinitionLifecycle";
import { retentionLabel } from "@opencuria/chat-core/imageVersions";
import { formatStorageBytes } from "@opencuria/chat-core/workspaceDisk";
import type {
  CapturedImage,
  ImageInstance,
} from "@opencuria/client/types/images";
import type {
  NativeFormItemRow,
  NativeFormRow,
  NativeFormSection,
  NativeFormTone,
} from "../../../ui/NativeForm.types";
import { count, formatDate } from "../../format";
import { route } from "../../routes";
import { deletionRoute } from "../DeletionPage";

const NATIVE_TONES: Record<ImageStatusTone, NativeFormTone> = {
  success: "success",
  progress: "accent",
  danger: "danger",
  muted: "muted",
};

/** The row color of an image definition or runner build status. */
export function nativeTone(tone: ImageStatusTone): NativeFormTone {
  return NATIVE_TONES[tone];
}

const BUSY = new Set(["capturing", "building"]);
const UNDELETABLE = new Set([
  "capturing",
  "building",
  "pending_deletion",
  "deleting",
  "deleted",
]);

/** Whether a version is being captured or built. */
function isVersionBusy(version: Pick<ImageInstance, "status">): boolean {
  return BUSY.has(version.status);
}

/** "v3", or "v?" for a version without a number. */
export function versionName(version: Pick<ImageInstance, "version">): string {
  return `v${version.version === null ? "?" : String(version.version)}`;
}

/** "v3 · Latest", "v2 · Removed when unused" or "v4 · Capturing…". */
function versionTitle(version: ImageInstance): string {
  const label = isVersionBusy(version)
    ? version.status === "building"
      ? "Building…"
      : "Capturing…"
    : retentionLabel(version);
  return [versionName(version), label].filter(Boolean).join(" · ");
}

/**
 * "Installed Playwright · Nov 4, 2026 · 2.1 GiB · Used by 2 workspaces".
 * Which workspaces use a version stays private to their owners.
 */
function versionSubtitle(version: ImageInstance): string {
  const used = version.workspace_count
    ? `Used by ${count(version.workspace_count, "workspace")}`
    : "";
  return [
    version.message || "No description",
    formatDate(version.created_at),
    formatStorageBytes(version.size_bytes ?? null),
    used,
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * The row of a version of the image `imageName`. A deletable version offers
 * a delete action and swipe, both handed to `open` as its deletion page.
 */
export function versionRow(
  version: ImageInstance,
  imageName: string,
  deletable: boolean,
  open: (route: string) => void,
): NativeFormItemRow {
  const name = versionName(version);
  const target = deletionRoute(
    { target_type: "image", target_id: version.id },
    `${imageName} · ${name}`,
  );
  return {
    kind: "item",
    id: `version-${version.id}`,
    testID: `version-${version.id}`,
    title: versionTitle(version),
    subtitle: versionSubtitle(version),
    busy: isVersionBusy(version),
    actions: deletable
      ? [
          {
            id: "delete",
            title: `Delete ${name}`,
            symbol: "trash",
            destructive: true,
          },
        ]
      : undefined,
    trailingSwipe: deletable
      ? [{ id: "delete", title: "Delete", symbol: "trash", destructive: true }]
      : undefined,
    onAction: () => {
      open(target);
    },
  };
}

/** Older versions of an active image can be deleted; the latest goes with the image. */
export function canDeleteVersion(
  version: ImageInstance,
  imageActive: boolean,
): boolean {
  return imageActive && !version.is_latest && !UNDELETABLE.has(version.status);
}

/** "v3 · 2 versions · 4.2 GiB · used by 1 workspace · Runner offline". */
export function capturedImageSubtitle(image: CapturedImage): string {
  const capturing = image.versions.some(
    (version) => version.status === "capturing",
  );
  return [
    image.latest_version
      ? `v${String(image.latest_version)}`
      : "No ready version",
    count(image.versions.length, "version"),
    formatStorageBytes(image.total_size_bytes),
    image.workspace_count
      ? `used by ${count(image.workspace_count, "workspace")}`
      : "",
    capturing ? "Capturing…" : "",
    image.status === "pending_deletion" ? "Deleting when unused" : "",
    image.runner_online ? "" : "Runner offline",
  ]
    .filter(Boolean)
    .join(" · ");
}

/** New workspaces from the latest version and, while active, renaming. */
function imageSection(
  image: CapturedImage,
  newWorkspace: (versionId: string) => void,
): NativeFormSection {
  const latest = image.versions.find(
    (version) => version.id === image.latest_id,
  );
  const rows: NativeFormRow[] = [];
  if (latest)
    rows.push({
      kind: "button",
      id: "new-workspace",
      title: "New workspace",
      symbol: "plus",
      disabled: !image.runner_online,
      onPress: () => {
        newWorkspace(latest.id);
      },
    });
  if (image.status === "active")
    rows.push({
      kind: "link",
      id: "rename",
      title: "Rename",
      symbol: "pencil",
      route: route("captured-image-rename", image.id),
    });
  return { id: "image", footer: capturedImageSubtitle(image), rows };
}

function versionsSection(
  image: CapturedImage,
  push: (route: string) => void,
): NativeFormSection {
  const active = image.status === "active";
  return {
    id: "versions",
    title: "Versions",
    footer: active
      ? "Swipe or long-press an older version to delete it. The latest version is deleted with the image."
      : undefined,
    rows: image.versions.map((version) =>
      versionRow(version, image.name, canDeleteVersion(version, active), push),
    ),
  };
}

function deleteSection(
  image: CapturedImage,
  push: (route: string) => void,
): NativeFormSection {
  return {
    id: "delete",
    rows: [
      {
        kind: "button",
        id: "delete-image",
        title: "Delete image",
        symbol: "trash",
        destructive: true,
        onPress: () => {
          push(
            deletionRoute(
              { target_type: "captured_image", target_id: image.id },
              image.name,
            ),
          );
        },
      },
    ],
  };
}

/** A captured image's page: new workspaces, renaming, versions, deletion. */
export function capturedImageSections(
  image: CapturedImage,
  newWorkspace: (versionId: string) => void,
  push: (route: string) => void,
): NativeFormSection[] {
  return [
    imageSection(image, newWorkspace),
    versionsSection(image, push),
    deleteSection(image, push),
  ];
}
