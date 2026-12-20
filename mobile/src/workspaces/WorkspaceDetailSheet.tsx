import React, { useCallback, useMemo, useState } from "react";
import { Alert, Modal, Platform, View } from "react-native";
import {
  UNLISTED_RUNNER_QEMU_LIMITS,
  isDesktopSizeValid,
  isWorkspaceSettingsChanged,
  qemuResourceLimits,
  workspaceSettingsForm,
  workspaceUpdatePayload,
  type WorkspaceSettingsForm,
} from "@opencuria/chat-core/workspaceCreation";
import {
  isOwnWorkspace,
  workspaceAllows,
} from "@opencuria/chat-core/workspaceAccess";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { NativeFormSection } from "../ui/NativeForm.types";
import type { ModalPrimaryAction } from "../ui/ModalFrame.types";
import { useTheme } from "../ui/theme";
import { showToast, type ToastOptions } from "../ui/toast";
import { ToastHost } from "../ui/ToastHost";
import {
  SettingsNavigationContext,
  type SettingsNavigation,
} from "../settings/SettingsContext";
import { SettingsNavigator } from "../settings/SettingsNavigator";
import { pathStackMoves } from "../settings/settingsPath";
import { SettingsPage } from "../settings/SettingsPage";
import { CaptureImageSheet } from "./CaptureImageSheet";
import type { WorkspaceCatalog } from "./useWorkspaceCatalog";
import { TestLoginsPage } from "./TestLoginsPage";
import {
  ACCESS_ROUTE,
  TEST_LOGINS_ROUTE,
  detailSections,
} from "./workspaceDetailSections";
import {
  pluginCredentialSections,
  resourcesValid,
} from "./workspaceFormSections";
import {
  confirmRecreateWorkspace,
  confirmRemoveWorkspace,
  errorText,
  startWorkspace,
  stopWorkspace,
} from "./workspaceOperations";
import { workspaceState } from "./workspacePresentation";

export interface WorkspaceDetailSheetProps {
  workspace: Workspace | null;
  client: OpenCuriaClient;
  catalog: WorkspaceCatalog;
  organizationId: string | null;
  canOpenChat: boolean;
  onClose: () => void;
  onOpenChat: (workspace: Workspace) => void;
  /** Reload workspaces after a change the server accepted. */
  onChanged: () => Promise<void>;
}

/**
 * One workspace: status and quick actions on top, then its settings and
 * removal, like an iOS settings page. Plugins and credentials live on a
 * pushed "Plugins & Credentials" page of the sheet's native navigation stack,
 * the test logins of its apps on a pushed "Test logins" page. Members of a
 * shared workspace see only what their access lets them change.
 */
export function WorkspaceDetailSheet(
  props: WorkspaceDetailSheetProps,
): React.JSX.Element | null {
  if (!props.workspace) return null;
  return (
    <DetailSheet
      key={props.workspace.id}
      {...props}
      workspace={props.workspace}
    />
  );
}

type DetailProps = WorkspaceDetailSheetProps & { workspace: Workspace };

/** The settings form; it follows server changes until edited. */
function useDetailForm(workspace: Workspace) {
  const [form, setForm] = useState<WorkspaceSettingsForm>(() =>
    workspaceSettingsForm(workspace),
  );
  const [touched, setTouched] = useState(false);
  const serverKey = JSON.stringify(workspaceSettingsForm(workspace));
  const [followed, setFollowed] = useState(serverKey);
  if (followed !== serverKey) {
    setFollowed(serverKey);
    if (!touched) setForm(workspaceSettingsForm(workspace));
  }
  const edit = (next: Partial<WorkspaceSettingsForm>) => {
    setTouched(true);
    setForm((previous) => ({ ...previous, ...next }));
  };
  return { form, edit };
}

/** How the save went: credentials still syncing, a restart, or done. */
function savedToast(
  result: Awaited<ReturnType<OpenCuriaClient["workspaces"]["update"]>>,
  workspace: Workspace,
  form: WorkspaceSettingsForm,
): ToastOptions {
  if (
    result.credential_sync_status === "pending" ||
    result.credential_sync_status === "failed"
  )
    return {
      title: "Workspace saved",
      message:
        (result.credential_sync_detail ?? "") ||
        "Credentials are applied once the runner synchronizes them.",
      tone: "warning",
    };
  if (result.active_operation === "restarting")
    return {
      title: "Workspace restarting",
      message: `${result.name} restarts to apply the new resources.`,
    };
  return {
    title: "Workspace saved",
    tone: "success",
    message:
      form.credentialIds.join() !== workspace.credential_ids.join() &&
      workspace.status !== "running"
        ? "Credentials apply the next time it starts."
        : undefined,
  };
}

/** Saves the settings, closes the sheet and names the outcome. */
async function saveWorkspace(
  { workspace, client, onClose, onChanged }: DetailProps,
  form: WorkspaceSettingsForm,
): Promise<void> {
  try {
    const result = await client.workspaces.update(
      workspace.id,
      workspaceUpdatePayload(workspace, form),
    );
    // Close first so the confirmation shows on the list beneath.
    onClose();
    showToast(savedToast(result, workspace, form));
    void onChanged();
  } catch (cause) {
    showToast({
      title: "Could not save workspace",
      message: errorText(cause, "Please try again."),
      tone: "error",
    });
  }
}

/** The sheet's own navigation stack (the pushed access page). */
function useSheetNavigation(close: () => void) {
  const [path, setPath] = useState<string[]>([]);
  const navigation = useMemo<SettingsNavigation>(
    () => ({
      ...pathStackMoves(setPath),
      close,
      choose: () => undefined,
      present: () => undefined,
    }),
    [close],
  );
  return { path, setPath, navigation };
}

/** Starts, stops, resets or captures the workspace, or opens its chat. */
function quickAction(
  props: DetailProps,
  capture: () => void,
): (id: string) => void {
  const { client, workspace } = props;
  const after = (ok: boolean) => {
    if (ok) void props.onChanged();
  };
  const actions: Readonly<Record<string, () => void>> = {
    open: () => {
      props.onOpenChat(workspace);
    },
    start: () => void startWorkspace(client, workspace).then(after),
    stop: () => void stopWorkspace(client, workspace).then(after),
    capture,
    reset: () => void confirmRecreateWorkspace(client, workspace).then(after),
  };
  return (id) => {
    actions[id]?.();
  };
}

/** Save, for those who manage the workspace; the others have no settings. */
function saveAction(
  props: DetailProps,
  form: WorkspaceSettingsForm,
  {
    ready,
    saving,
    setSaving,
  }: { ready: boolean; saving: boolean; setSaving: (saving: boolean) => void },
): ModalPrimaryAction | undefined {
  if (!workspaceAllows(props.workspace, "manage")) return undefined;
  return {
    title: "Save",
    onPress: () => {
      if (!ready) return;
      setSaving(true);
      void saveWorkspace(props, form).finally(() => {
        setSaving(false);
      });
    },
    disabled: !ready,
    busy: saving,
    testID: "workspace-save",
  };
}

function DetailSheet(props: DetailProps): React.JSX.Element {
  const { workspace, catalog, onClose } = props;
  const runner = catalog.runners.find(
    (entry) => entry.id === workspace.runner_id,
  );
  const limits = useMemo(
    () => qemuResourceLimits(runner, UNLISTED_RUNNER_QEMU_LIMITS),
    [runner],
  );
  const { form, edit } = useDetailForm(workspace);
  const [saving, setSaving] = useState(false);
  // Presented above this sheet, so it opens from here rather than the list.
  const [capturing, setCapturing] = useState(false);
  const state = workspaceState(workspace);
  const editable = state.actions.edit && !saving;
  const dirty = isWorkspaceSettingsChanged(workspace, form);
  const selection = pluginCredentialSections({
    catalog,
    organizationId: props.organizationId,
    pluginIds: form.pluginIds,
    credentialIds: form.credentialIds,
    onPluginIds: (pluginIds) => {
      edit({ pluginIds });
    },
    onCredentialIds: (credentialIds) => {
      edit({ credentialIds });
    },
    disabled: !editable,
  });
  // Members never see the owner's selection; it stays as it is.
  const valid =
    (!isOwnWorkspace(workspace) || selection.valid) &&
    settingsValid(form, limits);
  const close = useCallback(() => {
    if (dirty) confirmDiscard(onClose);
    else onClose();
  }, [dirty, onClose]);
  const sections = detailSections({
    workspace,
    state,
    runner,
    limits,
    form,
    edit,
    editable,
    canOpenChat: props.canOpenChat,
    summary: selection.summary,
    onQuickAction: quickAction(props, () => {
      setCapturing(true);
    }),
    onRemove: () => {
      removeWorkspace(props);
    },
  });

  return (
    <DetailModal
      {...props}
      dirty={dirty}
      close={close}
      pages={{ root: sections, access: selection.sections }}
      primaryAction={saveAction(props, form, {
        ready: dirty && valid && editable,
        saving,
        setSaving,
      })}
      capturing={capturing}
      onCaptureClosed={() => {
        setCapturing(false);
      }}
    />
  );
}

/** The pushed pages: plugins and credentials, and the test logins. */
function detailRoute(
  route: string,
  {
    client,
    workspace,
    access,
    primaryAction,
  }: Pick<DetailProps, "client" | "workspace"> & {
    access: NativeFormSection[];
    primaryAction: ModalPrimaryAction | undefined;
  },
): React.ReactNode {
  if (route === TEST_LOGINS_ROUTE)
    return <TestLoginsPage client={client} workspaceId={workspace.id} />;
  if (route !== ACCESS_ROUTE) return null;
  return (
    <SettingsPage
      title="Plugins & Credentials"
      sections={access}
      primaryAction={primaryAction}
      testID="workspace-access-page"
    />
  );
}

function DetailModal({
  workspace,
  client,
  catalog,
  onChanged,
  dirty,
  close,
  pages,
  primaryAction,
  capturing,
  onCaptureClosed,
}: DetailProps & {
  dirty: boolean;
  close: () => void;
  pages: { root: NativeFormSection[]; access: NativeFormSection[] };
  primaryAction: ModalPrimaryAction | undefined;
  capturing: boolean;
  onCaptureClosed: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { path, setPath, navigation } = useSheetNavigation(close);
  return (
    <Modal
      visible
      statusBarTranslucent
      navigationBarTranslucent
      animationType="slide"
      presentationStyle="pageSheet"
      // Unsaved changes keep the sheet until the close button confirms.
      allowSwipeDismissal={!dirty}
      // Back pops the sub page on Android before it closes the sheet.
      onRequestClose={() => {
        if (Platform.OS === "android" && path.length) navigation.pop();
        else close();
      }}
    >
      <SettingsNavigationContext.Provider value={navigation}>
        <View
          accessibilityViewIsModal
          onAccessibilityEscape={path.length ? navigation.pop : close}
          testID="workspace-detail-sheet"
          style={{ flex: 1, backgroundColor: theme.background }}
        >
          <SettingsNavigator
            path={path}
            onPathChange={setPath}
            root={
              <SettingsPage
                root
                title="Workspace"
                sections={pages.root}
                primaryAction={primaryAction}
              />
            }
            renderRoute={(route) =>
              detailRoute(route, {
                client,
                workspace,
                access: pages.access,
                primaryAction,
              })
            }
          />
        </View>
        <CaptureImageSheet
          workspace={capturing ? workspace : null}
          client={client}
          catalog={catalog}
          onClose={onCaptureClosed}
          onCaptured={async () => {
            await Promise.allSettled([onChanged(), catalog.reload()]);
          }}
        />
        {/* Inside the modal root, so VoiceOver can reach its toasts. */}
        <ToastHost />
      </SettingsNavigationContext.Provider>
    </Modal>
  );
}

/** A name, resources within the runner's limits and a valid desktop size. */
function settingsValid(
  form: WorkspaceSettingsForm,
  limits: ReturnType<typeof qemuResourceLimits>,
): boolean {
  return (
    Boolean(form.name.trim()) &&
    resourcesValid(form, limits) &&
    isDesktopSizeValid(form.desktopWidth, form.desktopHeight)
  );
}

/** Asks, removes the workspace and reloads the list. */
function removeWorkspace({
  client,
  workspace,
  onClose,
  onChanged,
}: DetailProps): void {
  void confirmRemoveWorkspace(client, workspace, onClose).then((ok) => {
    if (ok) void onChanged();
  });
}

function confirmDiscard(onClose: () => void): void {
  Alert.alert(
    "Discard changes?",
    "Your changes to this workspace are not saved.",
    [
      { text: "Keep editing", style: "cancel" },
      { text: "Discard", style: "destructive", onPress: onClose },
    ],
  );
}
