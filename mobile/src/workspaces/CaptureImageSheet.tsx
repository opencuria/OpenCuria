import React, { useState } from "react";
import {
  NEW_IMAGE,
  captureTargetCandidates,
  defaultCaptureTarget,
  nextImageVersion,
} from "@opencuria/chat-core/imageVersions";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { NativeFormSection } from "../ui/NativeForm.types";
import { NativeModal } from "../ui/NativeModal";
import { showToast } from "../ui/toast";
import type { WorkspaceCatalog } from "./useWorkspaceCatalog";
import { errorText } from "./workspaceOperations";
import { workspaceState } from "./workspacePresentation";

export interface CaptureImageSheetProps {
  workspace: Workspace | null;
  client: OpenCuriaClient;
  catalog: WorkspaceCatalog;
  onClose: () => void;
  onCaptured: () => Promise<void>;
}

const MESSAGE_LIMIT = 500;

/** Capture a workspace as a new image or as the next version of its image. */
export function CaptureImageSheet(
  props: CaptureImageSheetProps,
): React.JSX.Element | null {
  if (!props.workspace) return null;
  return (
    <CaptureSheet
      key={props.workspace.id}
      {...props}
      workspace={props.workspace}
    />
  );
}

/** The form's choices: target image, a new image's name and notes. */
interface CaptureForm {
  candidates: ReturnType<typeof captureTargetCandidates>;
  target: string;
  choose: (target: string) => void;
  name: string;
  setName: (name: string) => void;
  message: string;
  setMessage: (message: string) => void;
  submitting: boolean;
}

function targetSection(form: CaptureForm): NativeFormSection {
  const { candidates, target, submitting } = form;
  return {
    id: "target",
    title: "Save as",
    rows: [
      {
        kind: "picker",
        id: "capture-target",
        label: "Image",
        value: target,
        groups: [
          { options: [{ value: NEW_IMAGE, label: "New image" }] },
          ...(candidates.length
            ? [
                {
                  title: "New version of",
                  options: candidates.map((image) => ({
                    value: image.id,
                    label: `${image.name} · v${String(nextImageVersion(image))}`,
                  })),
                },
              ]
            : []),
        ],
        onChange: form.choose,
        disabled: submitting,
      },
      ...(target === NEW_IMAGE
        ? [
            {
              kind: "text" as const,
              id: "capture-name",
              label: "Image name",
              placeholder: "Image name, e.g. node-dev",
              value: form.name,
              onChange: form.setName,
              disabled: submitting,
            },
          ]
        : []),
    ],
  };
}

function notesSection(
  form: CaptureForm,
  blockedByCredentials: boolean,
): NativeFormSection {
  return {
    id: "message",
    title: "Notes",
    rows: [
      {
        kind: "text",
        id: "capture-message",
        label: "What changed?",
        placeholder: "Optional, e.g. Installed Playwright browsers",
        value: form.message,
        multiline: true,
        onChange: (value) => {
          form.setMessage(value.slice(0, MESSAGE_LIMIT));
        },
        disabled: form.submitting,
      },
    ],
    footer: blockedByCredentials
      ? "Credentials are still on disk. Start and stop the workspace to remove them before capturing."
      : "The workspace briefly stops and continues on the captured version. Files, chats and settings are kept; running processes stop.",
    footerTone: blockedByCredentials ? "danger" : "muted",
  };
}

/** Starts the capture, closes the sheet and names the outcome. */
async function captureImage(
  {
    workspace,
    client,
    onClose,
    onCaptured,
  }: CaptureImageSheetProps & {
    workspace: Workspace;
  },
  { target, name, message }: Pick<CaptureForm, "target" | "name" | "message">,
): Promise<void> {
  try {
    await client.workspaces.captureImage(
      workspace.id,
      target === NEW_IMAGE
        ? { name: name.trim(), message: message.trim() }
        : { captured_image_id: target, message: message.trim() },
    );
    onClose();
    showToast({
      title: "Capturing image",
      message: `${workspace.name} briefly stops and continues on the new version.`,
    });
    void onCaptured();
  } catch (cause) {
    showToast({
      title: "Capture refused",
      message: errorText(
        cause,
        "Check the runner's operations for the exact diagnostic.",
      ),
      tone: "error",
    });
  }
}

function useCaptureForm(
  workspace: Workspace,
  catalog: CaptureImageSheetProps["catalog"],
) {
  const candidates = captureTargetCandidates(catalog.capturedImages, workspace);
  const [chosen, setChosen] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [message, setMessage] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const form: CaptureForm = {
    candidates,
    target: chosen ?? defaultCaptureTarget(candidates, workspace),
    choose: setChosen,
    name,
    setName,
    message,
    setMessage,
    submitting,
  };
  return { form, setSubmitting };
}

function CaptureSheet(
  props: CaptureImageSheetProps & { workspace: Workspace },
): React.JSX.Element {
  const { workspace } = props;
  const { form, setSubmitting } = useCaptureForm(workspace, props.catalog);
  const state = workspaceState(workspace);
  const blockedByCredentials =
    workspace.status === "stopped" && workspace.credentials_present;
  const valid =
    state.actions.capture &&
    (form.target === NEW_IMAGE
      ? Boolean(form.name.trim())
      : form.candidates.some((image) => image.id === form.target));
  const capture = async () => {
    if (!valid || form.submitting) return;
    setSubmitting(true);
    try {
      await captureImage(props, form);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <NativeModal
      visible
      onClose={props.onClose}
      title="Capture image"
      primaryAction={{
        title: "Capture",
        onPress: () => {
          void capture();
        },
        disabled: !valid,
        busy: form.submitting,
        testID: "capture-submit",
      }}
      testID="capture-image-sheet"
      form={{
        sections: [
          targetSection(form),
          notesSection(form, blockedByCredentials),
        ],
      }}
    />
  );
}
