import React from "react";
import { MissingItemPage } from "../../MissingItemPage";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { showFailure, showSuccess } from "../../feedback";
import { useCapturedImages } from "./resources";
import { capturedImageSections } from "./images";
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
          showSuccess(
            "Creating workspace",
            "New workspace is being created from image.",
          );
          await refreshWorkspaces();
        }}
      />,
    );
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
      <MissingItemPage
        title="Captured image"
        things="captured image"
        resource={images}
        unavailable={{
          title: "Image unavailable",
          description: "This image no longer exists.",
        }}
        testID="settings-captured-image"
      />
    );

  return (
    <SettingsPage
      title={image.name}
      sections={capturedImageSections(image, newWorkspace, navigation.push)}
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
      showSuccess("Image renamed", `Image renamed to "${saved.name}".`);
      navigation.pop();
    } catch (cause) {
      showFailure("Rename failed", cause);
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
