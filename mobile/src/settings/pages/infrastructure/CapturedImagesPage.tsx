import React from "react";
import { getWorkspaceActionAvailability } from "@opencuria/chat-core/workspaceLifecycle";
import type { CapturedImage } from "@opencuria/client/types/images";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { route } from "../../routes";
import { loadFailure, refreshError } from "../../sections";
import {
  useSettings,
  useSettingsNavigation,
  type SettingsChoice,
} from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePolling } from "../../usePolling";
import { capturedImageSubtitle } from "./images";
import { useCapturedImages } from "./resources";
import { CaptureOverlay } from "./sheets";

/** Workspaces that can be captured now, to pick one from. */
function captureChoice(
  capturable: Workspace[],
  onSelect: (workspace: Workspace) => void,
): SettingsChoice {
  return {
    title: "Capture workspace",
    value: "",
    footer:
      "The workspace briefly stops and continues on the captured version. Files, chats and settings are kept; running processes stop.",
    emptyText:
      "No workspace can be captured right now. Running workspaces and stopped ones without credentials can be captured.",
    groups: [
      {
        options: capturable.map((workspace) => ({
          value: workspace.id,
          label: workspace.name,
          subtitle: workspace.status === "running" ? "Running" : "Stopped",
        })),
      },
    ],
    onSelect: (id) => {
      const workspace = capturable.find((entry) => entry.id === id);
      if (workspace) onSelect(workspace);
    },
  };
}

/** Picks a workspace and opens the capture sheet; lists reload afterwards. */
function useCapture(reload: () => Promise<void>): () => void {
  const { workspaces, refreshWorkspaces } = useSettings();
  const navigation = useSettingsNavigation();
  const capturable = workspaces.filter(
    (workspace) => getWorkspaceActionAvailability(workspace).capture,
  );
  const open = (workspace: Workspace) => {
    navigation.present(
      <CaptureOverlay
        workspace={workspace}
        onClose={() => {
          navigation.present(null);
        }}
        onCaptured={async () => {
          navigation.present(null);
          showToast({
            title: "Image capturing",
            message: "Image is being captured.",
            tone: "success",
          });
          await Promise.allSettled([reload(), refreshWorkspaces()]);
        }}
      />,
    );
  };
  return () => {
    navigation.choose(captureChoice(capturable, open));
  };
}

function isCapturing(image: CapturedImage): boolean {
  return image.versions.some((version) => version.status === "capturing");
}

function imagesSection(
  images: CapturedImage[],
  push: (route: string) => void,
): NativeFormSection {
  return {
    id: "images",
    footer:
      "Versioned images captured from your workspaces. New workspaces always use the latest version.",
    rows: images.map((image) => ({
      kind: "item",
      id: `image-${image.id}`,
      testID: `image-${image.id}`,
      title: image.name,
      subtitle: capturedImageSubtitle(image),
      subtitleTone:
        image.status === "active" && image.runner_online ? "muted" : "warning",
      busy: isCapturing(image),
      onPress: () => {
        push(route("captured-image", image.id));
      },
    })),
  };
}

/** Versioned images captured from workspaces; new workspaces use the latest version. */
export function CapturedImagesPage(): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const images = useCapturedImages();
  const capturing = (images.data ?? []).some(isCapturing);
  usePolling(images.reload, capturing ? 3000 : 15000, Boolean(images.data));
  const capture = useCapture(images.reload);

  const sections: NativeFormSection[] = images.data?.length
    ? [imagesSection(images.data, navigation.push)]
    : [];
  const failure = images.data
    ? undefined
    : loadFailure("captured images", images);
  const captureAction = {
    title: "Capture image",
    symbol: "camera" as const,
    onPress: capture,
  };

  return (
    <SettingsPage
      title="Captured images"
      sections={
        failure ? [] : [...refreshError("captured-images", images), ...sections]
      }
      loading={!images.data && !images.error}
      onRefresh={images.reload}
      empty={
        failure ?? {
          title: "No captured images yet",
          description:
            "Capture a workspace to reuse its filesystem for new workspaces.",
          symbol: "camera",
          action: { ...captureAction, testID: "empty-capture-image" },
        }
      }
      primaryAction={{ ...captureAction, testID: "capture-image" }}
      testID="settings-captured-images"
    />
  );
}
