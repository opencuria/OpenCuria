import { appendUploadMentions } from "@opencuria/chat-core/chatUploads";
import type {
  HarnessId,
  HarnessSession,
  HarnessSessionMode,
} from "@opencuria/chat-core/harness";
import {
  sessionRecentModel,
  type RecentModelEntry,
} from "@opencuria/chat-core/recentModels";
import type { ScheduledTask } from "@opencuria/chat-core/scheduledTasks";
import {
  formatSendTime,
  sendLaterTaskInput,
} from "@opencuria/chat-core/sendLater";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { ComposerSubmission } from "../components/composer/ChatComposer.types";
import {
  uploadAttachments,
  type ComposerAttachment,
} from "../platform/pickers";
import type { ChatController } from "../state/chat/chatController";
import type { ChatRunOptions } from "../state/chat/chatSnapshot";
import type { DraftFollowRule } from "../state/useChatDraft";
import { showToast } from "../ui/toast";
import type { ChatNavigator } from "./chatNavigator";

/** The composer's run settings for the next message. */
interface RunSelection {
  harness: HarnessId;
  mode: HarnessSessionMode;
  model: string;
  effort: string;
}

/** The requests submitting makes besides the chat controller's. */
interface ComposerClient {
  files: Pick<OpenCuriaClient["files"], "createUpload" | "forget">;
  scheduledTasks: Pick<OpenCuriaClient["scheduledTasks"], "create">;
}

/** The chat controller's part that sends, steers, edits and schedules. */
type ComposerController = Pick<
  ChatController,
  "getSnapshot" | "previewPrompt" | "steer" | "send" | "edit" | "schedule"
>;

/** What submitting reads and changes, as of the render it runs after. */
export interface ComposerContext extends RunSelection {
  client: ComposerClient | null;
  controller: ComposerController | null;
  workspace: Workspace | null;
  /** The chat on screen. */
  activeSessionId: string | null;
  navigationReady: boolean;
  ready: boolean;
  activeIsSubtask: boolean;
  chatUnavailable: boolean;
  draft: string;
  setDraft: (update: string | ((current: string) => string)) => void;
  followDraft: (rule: DraftFollowRule | null) => () => void;
  setAttachments: (files: ComposerAttachment[]) => void;
  setMode: (mode: HarnessSessionMode) => void;
  /** The next new chat starts with what this message ran with. */
  rememberModel: (used: RecentModelEntry) => void;
  /** Its generation changes with every navigation; older results are dropped. */
  navigator: ChatNavigator;
  loadOverview: (background?: boolean) => Promise<void>;
  setError: (error: string | null) => void;
  onScheduledTask: (task: ScheduledTask) => void;
}

/** The chat a submission belongs to; a change while uploading makes it stale. */
interface Owner {
  generation: number;
  workspaceId: string;
  sessionId: string | null;
}

/** The parts a send or schedule needs; throws while the chat cannot take one. */
function sendParts(context: ComposerContext, action: string) {
  const { client, controller, workspace } = context;
  if (
    !client ||
    !controller ||
    !workspace ||
    !context.navigationReady ||
    !context.ready ||
    context.activeIsSubtask
  )
    throw new Error(
      `Choose an available, running workspace before ${action} a message.`,
    );
  const owner: Owner = {
    generation: context.navigator.generation,
    workspaceId: workspace.id,
    sessionId: context.activeSessionId,
  };
  return { client, controller, owner };
}

/** The user moved on to another workspace (or another account). */
function workspaceChanged(navigator: ChatNavigator, owner: Owner): boolean {
  return (
    owner.generation !== navigator.generation ||
    navigator.workspaceId !== owner.workspaceId
  );
}

function runOptions(context: RunSelection, skillIds: string[]): ChatRunOptions {
  return {
    harnessId: context.harness,
    mode: context.mode,
    model: context.model,
    reasoningEffort: context.effort,
    skillIds,
  };
}

/** What uploading the attachments of a submission needs. */
interface UploadRequest {
  client: ComposerClient;
  workspaceId: string;
  submission: ComposerSubmission;
  /** False once the chat changed while uploading; then nothing is sent. */
  stillOwned: () => boolean;
  /** The message for a changed chat. */
  changed: string;
}

/** Uploads the attachments and returns the prompt that mentions them. */
async function uploadedPrompt({
  client,
  workspaceId,
  submission,
  stillOwned,
  changed,
}: UploadRequest): Promise<string> {
  const files = submission.attachments;
  const paths = files.length
    ? await uploadAttachments(client, workspaceId, files)
    : [];
  if (!stillOwned()) throw new Error(changed);
  const prompt = appendUploadMentions(submission.text, paths);
  if (!prompt.trim())
    throw new Error("Attach a file or enter a message first.");
  return prompt;
}

/** The workspace, conversation and generation are still those of `owner`. */
function ownedBy(
  context: ComposerContext,
  controller: ComposerController,
  owner: Owner,
): () => boolean {
  return () =>
    !workspaceChanged(context.navigator, owner) &&
    controller.getSnapshot().activeSessionId === owner.sessionId;
}

/** Remembers what the server accepted, wherever the user is by now. */
function rememberRun(context: ComposerContext, accepted: HarnessSession): void {
  const used = sessionRecentModel(accepted, context.model);
  if (used) context.rememberModel(used);
}

/** The draft and attachments a sent message took (unless typed on since). */
function clearSent(context: ComposerContext, text: string): void {
  const submitted = context.draft;
  context.setDraft((current) =>
    current === submitted || current.trim() === text ? "" : current,
  );
  context.setAttachments([]);
  context.setError(null);
}

/** What is typed while a new chat is created stays with that chat. */
function followNewChat(context: ComposerContext, owner: Owner) {
  if (owner.sessionId) return undefined;
  return context.followDraft(
    (from, to) =>
      !from.sessionId &&
      Boolean(to.sessionId) &&
      to.workspaceId === owner.workspaceId,
  );
}

/**
 * Sends the composer's message, or steers the running agent with it. The text
 * shows while attachments upload; their mentions follow.
 */
export async function sendSubmission(
  context: ComposerContext,
  submission: ComposerSubmission,
): Promise<void> {
  const { client, controller, owner } = sendParts(context, "sending");
  const options = runOptions(context, submission.skillIds);
  const busy = () => controller.getSnapshot().activeSession?.status === "busy";
  // A steer goes to the queue instead of a preview.
  const dropPreview =
    submission.attachments.length && !busy()
      ? controller.previewPrompt(submission.text, options)
      : undefined;
  const stopFollowing = followNewChat(context, owner);
  try {
    const prompt = await uploadedPrompt({
      client,
      workspaceId: owner.workspaceId,
      submission,
      stillOwned: ownedBy(context, controller, owner),
      changed:
        "The workspace or conversation changed before sending. Please try again.",
    });
    // A running agent receives the message in its current turn.
    if (busy()) {
      await controller.steer(prompt, options);
      if (!workspaceChanged(context.navigator, owner))
        clearSent(context, submission.text);
      return;
    }
    const accepted = await controller.send(prompt, options);
    rememberRun(context, accepted);
    if (workspaceChanged(context.navigator, owner)) return;
    clearSent(context, submission.text);
    context.setMode(accepted.mode);
    await context.loadOverview(true);
  } finally {
    // Sent prompts were taken over; this only takes back an unsent one.
    dropPreview?.();
    stopFollowing?.();
  }
}

/** A sent prompt being edited in the composer. */
export interface EditTarget {
  messageId: string;
  sessionId: string;
}

/** Sends an edited prompt: the chat restarts from it. */
export async function submitPromptEdit(
  context: ComposerContext,
  target: EditTarget | null,
  submission: ComposerSubmission,
): Promise<EditTarget> {
  const { client, controller, workspace } = context;
  if (
    !client ||
    !controller ||
    !workspace ||
    !target ||
    context.chatUnavailable
  )
    throw new Error(
      "Choose an available, running workspace before editing a message.",
    );
  const generation = context.navigator.generation;
  const prompt = await uploadedPrompt({
    client,
    workspaceId: workspace.id,
    submission,
    stillOwned: () =>
      generation === context.navigator.generation &&
      controller.getSnapshot().activeSessionId === target.sessionId,
    changed: "The conversation changed before sending. Please try again.",
  });
  const accepted = await controller.edit(
    target.messageId,
    prompt,
    runOptions(context, submission.skillIds),
    target.sessionId,
  );
  rememberRun(context, accepted);
  return target;
}

/** After an edit was sent the lists show the new message. */
export async function finishPromptEdit(
  context: ComposerContext,
): Promise<void> {
  context.setError(null);
  await context.loadOverview(true);
}

/**
 * "Send later": an open chat gets a scheduled message; a new chat becomes a
 * one-time scheduled task that starts it.
 */
export async function scheduleSubmission(
  context: ComposerContext,
  submission: ComposerSubmission,
  sendAt: Date,
): Promise<void> {
  const { client, controller, owner } = sendParts(context, "scheduling");
  const prompt = await uploadedPrompt({
    client,
    workspaceId: owner.workspaceId,
    submission,
    stillOwned: ownedBy(context, controller, owner),
    changed:
      "The workspace or conversation changed before scheduling. Please try again.",
  });
  if (owner.sessionId) {
    await controller.schedule(
      prompt,
      sendAt,
      runOptions(context, submission.skillIds),
    );
  } else {
    const task = await client.scheduledTasks.create(
      sendLaterTaskInput({
        workspaceId: owner.workspaceId,
        prompt,
        at: sendAt,
        mode: context.mode,
        harnessId: context.harness,
        model: context.model,
        reasoningEffort: context.effort,
        skillIds: submission.skillIds,
      }),
    );
    context.onScheduledTask(task);
    showToast({
      title: "New chat scheduled",
      message: formatSendTime(sendAt),
      tone: "success",
    });
  }
  if (owner.generation === context.navigator.generation) {
    context.setAttachments([]);
    context.setError(null);
  }
}
