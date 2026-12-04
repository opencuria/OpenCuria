import React from "react";
import type { CapturedImage } from "@opencuria/client/types/images";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { route } from "../../routes";
import { loadFailure } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { deletionRoute } from "../DeletionPage";
import { useCapturedImages } from "./resources";
import { canDeleteVersion, capturedImageSubtitle, versionRow } from "./images";
import { CreateWorkspaceOverlay } from "./sheets";

/** The captured images and the one with `imageId`, once loaded. */
function useCapturedImage(imageId: string) {
  const images = useCapturedImages();
  return { images, image: images.data?.find((entry) => entry.id === imageId) };
}

/** Opens the new-workspace sheet for a version; the list then reloads. */
function useNewWorkspace(): (versionId: string) => void {
  const { refreshWorkspaces } = useSettings();
  const navigation = useSettingsNavigation();
  return (versionId) => {
    navigation.present(
      <CreateWorkspaceOverlay
        imageValue={`captured:${versionId}`}
        onClose={() => {
          navigation.present(null);
        }}
        onCreated={async () => {
          navigation.present(null);
          showToast({
            title: "Creating workspace",
            message: "New workspace is being created from image.",
            tone: "success",
          });
          await refreshWorkspaces();
        }}
      />,
    );
  };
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

/** One captured image: new workspaces from it, renaming, its versions and deletion. */
export function CapturedImagePage({
  imageId,
}: {
  imageId: string;
}): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const { images, image } = useCapturedImage(imageId);
  const newWorkspace = useNewWorkspace();
  if (!image)
    return (
      <SettingsPage
        title="Captured image"
        sections={[]}
        loading={!images.data && !images.error}
        empty={
          loadFailure("captured image", images) ?? {
            title: "Image unavailable",
            description: "This image no longer exists.",
            symbol: "exclamationmark.triangle",
          }
        }
        testID="settings-captured-image"
      />
    );

  return (
    <SettingsPage
      title={image.name}
      sections={[
        imageSection(image, newWorkspace),
        versionsSection(image, navigation.push),
        deleteSection(image, navigation.push),
      ]}
      onRefresh={images.reload}
      testID="settings-captured-image"
    />
  );
}

/** Renames a captured image; an empty or unchanged name changes nothing. */
export function RenameCapturedImagePage({
  imageId,
}: {
  imageId: string;
}): React.JSX.Element {
  const { client } = useSettings();
  const navigation = useSettingsNavigation();
  const { images, image } = useCapturedImage(imageId);
  const [name, setName] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const value = name ?? image?.name ?? "";
  const changed = Boolean(image && value.trim() && value.trim() !== image.name);

  const save = async () => {
    if (!image || !changed) {
      navigation.pop();
      return;
    }
    setBusy(true);
    try {
      const saved = await client.images.renameCaptured(image.id, value.trim());
      images.set((current) =>
        (current ?? []).map((entry) =>
          entry.id === saved.id ? { ...entry, ...saved } : entry,
        ),
      );
      showToast({
        title: "Image renamed",
        message: `Image renamed to "${saved.name}".`,
        tone: "success",
      });
      navigation.pop();
    } catch (cause) {
      showToast({
        title: "Rename failed",
        message: cause instanceof Error ? cause.message : "Please try again.",
        tone: "error",
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <SettingsPage
      title="Rename image"
      sections={[
        {
          id: "name",
          rows: [
            {
              kind: "text",
              id: "image-name",
              label: "Name",
              placeholder: "e.g. node-dev",
              value,
              autoFocus: true,
              onChange: setName,
              onSubmit: () => void save(),
            },
          ],
        },
      ]}
      primaryAction={{
        title: "Save",
        onPress: () => void save(),
        busy,
        disabled: !changed || busy,
        testID: "save-image-name",
      }}
      testID="settings-rename-image"
    />
  );
}
