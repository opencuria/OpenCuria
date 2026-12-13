import React, { useEffect, useMemo, useRef, useState } from "react";
import { Alert } from "react-native";
import {
  compatibleRunners,
  defaultWorkspaceImageOption,
  definitionImageInstanceForRunner,
  fitQemuResources,
  qemuResourceLimits,
  workspaceImageOptions,
  type QemuResourceLimits,
  type QemuResources,
  type WorkspaceImageOption,
} from "@opencuria/chat-core/workspaceCreation";
import { imageOsBadge } from "@opencuria/chat-core/imageDefinitionLifecycle";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { NativeFormRow, NativeFormSection } from "../ui/NativeForm.types";
import { errorRows } from "../ui/formStates";
import { NativeModal } from "../ui/NativeModal";
import { showToast } from "../ui/toast";
import type { WorkspaceCatalog } from "./useWorkspaceCatalog";
import {
  pluginCredentialSections,
  resourceRows,
  resourcesValid,
} from "./workspaceFormSections";
import { errorText } from "./workspaceOperations";

export interface CreateWorkspaceSheetProps {
  visible: boolean;
  client: OpenCuriaClient;
  catalog: WorkspaceCatalog;
  organizationId: string | null;
  onClose: () => void;
  /** The server accepted the workspace; it is provisioning now. */
  onCreated: (workspaceId: string) => Promise<void>;
  /** Preselected image option, e.g. `captured:<latest version id>`. */
  initialImageValue?: string;
}

function repoName(url: string): string {
  const last = url.replace(/\/+$/, "").split("/").pop() ?? "";
  return last.replace(/\.git$/, "") || url;
}

/** A picker entry for an image, e.g. "Windows 11 · Windows". */
function imagePickerOption(option: WorkspaceImageOption): {
  value: string;
  label: string;
} {
  const badge = imageOsBadge(option.guestOs);
  return {
    value: option.value,
    label: badge ? `${option.label} · ${badge}` : option.label,
  };
}

/** "New workspace": name and image first; repositories, plugins and resources below. */
export function CreateWorkspaceSheet(
  props: CreateWorkspaceSheetProps,
): React.JSX.Element | null {
  if (!props.visible) return null;
  return <CreateSheet {...props} />;
}

const REMOVE = {
  id: "remove",
  title: "Remove",
  symbol: "trash",
  destructive: true,
} as const;

/** The form's entries and choices. */
function useCreateForm(initialImageValue: string) {
  const [name, setName] = useState("");
  const [imageValue, setImageValue] = useState(initialImageValue);
  const [runnerId, setRunnerId] = useState("");
  const [resources, setResources] = useState<QemuResources | null>(null);
  const [repos, setRepos] = useState<string[]>([]);
  const [repoInput, setRepoInput] = useState("");
  const [pluginIds, setPluginIds] = useState<string[]>([]);
  const [credentialIds, setCredentialIds] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  /** Adds the typed repository; returns the list with it. */
  const addRepo = (): string[] => {
    const trimmed = repoInput.trim();
    if (!trimmed || repos.includes(trimmed)) return repos;
    const next = [...repos, trimmed];
    setRepos(next);
    setRepoInput("");
    return next;
  };
  return {
    name,
    setName,
    imageValue,
    setImageValue,
    runnerId,
    setRunnerId,
    resources,
    setResources,
    repos,
    setRepos,
    repoInput,
    setRepoInput,
    addRepo,
    pluginIds,
    setPluginIds,
    credentialIds,
    setCredentialIds,
    submitting,
    setSubmitting,
  };
}

type CreateForm = ReturnType<typeof useCreateForm>;

/** The image, its runner and the resources within the runner's limits. */
function useImageChoice(catalog: WorkspaceCatalog, form: CreateForm) {
  const options = useMemo(
    () =>
      workspaceImageOptions({
        definitions: catalog.definitions,
        buildsByDefinition: catalog.buildsByDefinition,
        capturedImages: catalog.capturedImages,
        runners: catalog.runners,
      }),
    [
      catalog.definitions,
      catalog.buildsByDefinition,
      catalog.capturedImages,
      catalog.runners,
    ],
  );
  const all = [...options.definitions, ...options.captured];
  const selected =
    all.find((option) => option.value === form.imageValue) ??
    defaultWorkspaceImageOption(options);
  const runners = compatibleRunners(selected, catalog.runners);
  const runner =
    runners.find((entry) => entry.id === form.runnerId) ?? runners[0] ?? null;
  // The image's minimums (e.g. Windows) raise the runner's minimums and defaults.
  const limits = qemuResourceLimits(runner, undefined, selected?.minimums);
  useFittedResources(limits, form.setResources);
  const effective = form.resources ?? {
    vcpus: limits.defaultVcpus,
    memoryMb: limits.defaultMemoryMb,
    diskSizeGb: limits.defaultDiskSizeGb,
  };
  return { options, all, selected, runners, runner, limits, effective };
}

type ImageChoice = ReturnType<typeof useImageChoice>;

/** Resources follow the runner's defaults unless customized and still valid. */
function useFittedResources(
  limits: QemuResourceLimits,
  setResources: (
    update: (current: QemuResources | null) => QemuResources | null,
  ) => void,
): void {
  const previousLimits = useRef<QemuResourceLimits>(limits);
  const limitsKey = JSON.stringify(limits);
  useEffect(() => {
    const previous = previousLimits.current;
    const next = JSON.parse(limitsKey) as QemuResourceLimits;
    previousLimits.current = next;
    setResources((current) =>
      current ? fitQemuResources(current, previous, next) : null,
    );
  }, [limitsKey, setResources]);
}

/** What the sections are built from. */
interface CreateContext {
  form: CreateForm;
  image: ImageChoice;
  catalog: WorkspaceCatalog;
  chooseImage: (value: string) => void;
}

function imageRows({
  form,
  image,
  catalog,
  chooseImage,
}: CreateContext): NativeFormRow[] {
  const { options } = image;
  if (image.all.length)
    return [
      {
        kind: "picker",
        id: "image",
        label: "Image",
        value: image.selected?.value ?? "",
        groups: [
          ...(options.definitions.length
            ? [
                {
                  title: "Organization images",
                  options: options.definitions.map(imagePickerOption),
                },
              ]
            : []),
          ...(options.captured.length
            ? [
                {
                  title: "Captured images",
                  options: options.captured.map(imagePickerOption),
                },
              ]
            : []),
        ],
        onChange: chooseImage,
        disabled: form.submitting,
      },
    ];
  if (catalog.imageError)
    return errorRows(
      "images",
      catalog.imageError,
      () => void catalog.reload(),
      catalog.loading,
    );
  return [
    catalog.loading
      ? { kind: "note", id: "no-images", text: "Loading images…", busy: true }
      : {
          kind: "note",
          id: "no-images",
          text: "No organization or captured images are available on an online runner.",
          tone: "danger",
          symbol: "exclamationmark.triangle",
        },
  ];
}

function repositorySection({ form }: CreateContext): NativeFormSection {
  return {
    id: "repositories",
    title: "Repositories",
    rows: [
      ...form.repos.map(
        (repo): NativeFormRow => ({
          kind: "item",
          id: `repo-${repo}`,
          title: repoName(repo),
          subtitle: repo,
          actions: [REMOVE],
          trailingSwipe: [REMOVE],
          onAction: () => {
            form.setRepos((current) =>
              current.filter((entry) => entry !== repo),
            );
          },
        }),
      ),
      {
        kind: "text",
        id: "repo-input",
        label: "Repository URL",
        placeholder: "https://github.com/owner/repo",
        keyboard: "url",
        value: form.repoInput,
        onChange: form.setRepoInput,
        onSubmit: () => {
          form.addRepo();
        },
        disabled: form.submitting,
      },
      {
        kind: "button",
        id: "repo-add",
        title: "Add repository",
        symbol: "plus",
        disabled: !form.repoInput.trim() || form.submitting,
        onPress: () => {
          form.addRepo();
        },
      },
    ],
    footer: "Optional. Cloned into /workspace when the workspace is created.",
  };
}

function runnerRow({ form, image }: CreateContext): NativeFormRow {
  const { runner, runners } = image;
  if (runners.length <= 1)
    return {
      kind: "value",
      id: "runner",
      label: "Runner",
      value: runner ? runner.name || runner.id.slice(0, 8) : "—",
    };
  return {
    kind: "picker",
    id: "runner",
    label: "Runner",
    value: runner?.id ?? "",
    groups: [
      {
        options: runners.map((entry) => ({
          value: entry.id,
          label: entry.name || entry.id.slice(0, 8),
        })),
      },
    ],
    onChange: form.setRunnerId,
    disabled: form.submitting,
  };
}

function resourcesSection(context: CreateContext): NativeFormSection {
  const { form, image } = context;
  return {
    id: "resources",
    title: "Resources",
    rows: [
      runnerRow(context),
      ...resourceRows({
        resources: image.effective,
        limits: image.limits,
        onChange: form.setResources,
        disabled: form.submitting || !image.runner,
      }),
    ],
    footer: "Only online runners with the selected image are listed.",
  };
}

function createSections(
  context: CreateContext,
  selection: NativeFormSection[],
): NativeFormSection[] {
  const captured = context.image.selected?.kind === "captured";
  return [
    {
      id: "workspace",
      rows: [
        {
          kind: "text",
          id: "workspace-name",
          label: "Name",
          placeholder: "Name, e.g. billing-service",
          value: context.form.name,
          onChange: context.form.setName,
          disabled: context.form.submitting,
        },
        ...imageRows(context),
      ],
      footer: captured
        ? "Clones of a captured image keep its runner and resources."
        : undefined,
    },
    ...(captured ? [] : [repositorySection(context)]),
    ...selection,
    ...(captured ? [] : [resourcesSection(context)]),
  ];
}

/** Anything the user entered or chose; closing then asks to discard it. */
function formDirty(form: CreateForm, initialImageValue: string): boolean {
  return (
    Boolean(form.name.trim() || form.repoInput.trim()) ||
    form.repos.length > 0 ||
    form.pluginIds.length > 0 ||
    form.credentialIds.length > 0 ||
    form.resources !== null ||
    Boolean(form.runnerId) ||
    form.imageValue !== initialImageValue
  );
}

/** Asks the server for the workspace: a clone or a new one from an image. */
function requestWorkspace(
  client: OpenCuriaClient,
  form: CreateForm,
  image: ImageChoice,
  imageInstanceId: string | null,
): Promise<{ workspace_id: string }> {
  const { selected, runner, effective } = image;
  const common = {
    name: form.name.trim(),
    credential_ids: form.credentialIds,
    plugin_ids: form.pluginIds,
  };
  if (selected?.kind === "captured")
    return client.images.createWorkspace(selected.capturedImageId, common);
  if (!imageInstanceId)
    return Promise.reject(new Error("Choose an image first."));
  return client.workspaces.create({
    ...common,
    image_id: imageInstanceId,
    repos: form.addRepo(),
    runner_id: runner?.id ?? null,
    qemu_vcpus: effective.vcpus,
    qemu_memory_mb: effective.memoryMb,
    qemu_disk_size_gb: effective.diskSizeGb,
  });
}

/** Creates the workspace and names the outcome. */
async function submitWorkspace({
  client,
  form,
  image,
  imageInstanceId,
  onCreated,
}: {
  client: OpenCuriaClient;
  form: CreateForm;
  image: ImageChoice;
  imageInstanceId: string | null;
  onCreated: (workspaceId: string) => Promise<void>;
}): Promise<void> {
  form.setSubmitting(true);
  try {
    const result = await requestWorkspace(client, form, image, imageInstanceId);
    // The parent closes this sheet; the toast then shows on the list.
    await onCreated(result.workspace_id);
    showToast({
      title: "Creating workspace",
      message: "Provisioning started. This can take a moment.",
    });
  } catch (cause) {
    showToast({
      title: "Could not create workspace",
      message: errorText(cause, "Please try again."),
      tone: "error",
    });
  } finally {
    form.setSubmitting(false);
  }
}

function CreateSheet({
  client,
  catalog,
  organizationId,
  onClose,
  onCreated,
  initialImageValue = "",
}: CreateWorkspaceSheetProps): React.JSX.Element {
  const form = useCreateForm(initialImageValue);
  const image = useImageChoice(catalog, form);
  const { selected } = image;
  const captured = selected?.kind === "captured";
  const chooseImage = (value: string) => {
    if (value === selected?.value) return;
    form.setImageValue(value);
    form.setRunnerId("");
    // Plugins and credentials depend on the image, as in the webapp.
    form.setPluginIds([]);
    form.setCredentialIds([]);
  };
  const selection = pluginCredentialSections({
    catalog,
    organizationId,
    pluginIds: form.pluginIds,
    credentialIds: form.credentialIds,
    onPluginIds: form.setPluginIds,
    onCredentialIds: form.setCredentialIds,
    disabled: form.submitting,
  });
  const imageInstanceId = definitionImageInstanceForRunner(
    selected,
    image.runner?.id,
  );
  const valid =
    Boolean(form.name.trim()) &&
    Boolean(selected) &&
    selection.valid &&
    (captured ||
      (Boolean(imageInstanceId) &&
        resourcesValid(image.effective, image.limits)));
  const dirty = formDirty(form, initialImageValue);
  const create = () => {
    if (valid && !form.submitting)
      void submitWorkspace({ client, form, image, imageInstanceId, onCreated });
  };

  return (
    <NativeModal
      visible
      onClose={() => {
        if (dirty) confirmDiscard(onClose);
        else onClose();
      }}
      title="New workspace"
      swipeToDismiss={!dirty}
      primaryAction={{
        title: captured ? "Clone" : "Create",
        onPress: create,
        disabled: !valid,
        busy: form.submitting,
        testID: "workspace-create",
      }}
      testID="create-workspace-sheet"
      form={{
        sections: createSections(
          { form, image, catalog, chooseImage },
          selection.sections,
        ),
      }}
    />
  );
}

function confirmDiscard(onClose: () => void): void {
  Alert.alert("Discard changes?", "This workspace is not created yet.", [
    { text: "Keep editing", style: "cancel" },
    { text: "Discard", style: "destructive", onPress: onClose },
  ]);
}
