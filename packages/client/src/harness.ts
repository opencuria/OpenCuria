import type {
  HarnessForkIn,
  HarnessMessageEditIn,
  HarnessMessageIn,
  HarnessPart,
  HarnessPermissionResponse,
  HarnessScheduledMessageIn,
  HarnessSessionCreateIn,
  HarnessSessionMode,
  HarnessSessionPatchIn,
  HarnessPermissionRequest,
} from "@opencuria/chat-core/harness";
import type { ApiClient } from "./api";
import type { AgentConfigInput } from "@opencuria/chat-core/harnessAgents";
import type {
  HarnessTimeline,
  HarnessTimelineRange,
  ProviderConfigInput,
  RecentModelUsage,
} from "./types/harness";

/** Share chat routes while resolving the caller's current transport and context. */
export function createHarnessApi(getApi: () => ApiClient) {
  const session = "/harness/sessions/{session_id}" as const;
  const message = `${session}/messages/{message_id}` as const;
  const scheduled = `${session}/scheduled-messages/{message_id}` as const;
  const at = (sessionId: string) => ({ session_id: sessionId });

  return {
    listConversations: (signal?: AbortSignal) =>
      getApi().get("/harness/conversations/", { signal }),
    listSessions: (workspaceId: string, signal?: AbortSignal) =>
      getApi().get("/workspaces/{workspace_id}/harness/sessions/", {
        path: { workspace_id: workspaceId },
        signal,
      }),
    createSession: (
      workspaceId: string,
      input: HarnessSessionCreateIn,
      signal?: AbortSignal,
    ) =>
      getApi().post("/workspaces/{workspace_id}/harness/sessions/", {
        path: { workspace_id: workspaceId },
        body: input,
        signal,
      }),
    send: (sessionId: string, input: HarnessMessageIn, signal?: AbortSignal) =>
      getApi().post(`${session}/message`, {
        path: at(sessionId),
        body: input,
        signal,
      }),
    /** The realtime contract owns the timeline's message and request shapes. */
    timeline: async (
      sessionId: string,
      signal?: AbortSignal,
      range: HarnessTimelineRange = {},
    ): Promise<HarnessTimeline> =>
      (await getApi().get(`${session}/timeline`, {
        path: at(sessionId),
        query: range,
        signal,
      })) as HarnessTimeline,
    getPart: async (
      sessionId: string,
      partId: string,
      signal?: AbortSignal,
    ): Promise<HarnessPart> =>
      (await getApi().get(`${session}/parts/{part_id}`, {
        path: { session_id: sessionId, part_id: partId },
        signal,
      })) as HarnessPart,
    listTodos: (sessionId: string, signal?: AbortSignal) =>
      getApi().get(`${session}/todos`, { path: at(sessionId), signal }),
    abort: (sessionId: string, signal?: AbortSignal) =>
      getApi().post(`${session}/abort`, { path: at(sessionId), signal }),
    edit: (
      sessionId: string,
      messageId: string,
      input: HarnessMessageEditIn,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${message}/edit`, {
        path: { session_id: sessionId, message_id: messageId },
        body: input,
        signal,
      }),
    fork: (
      sessionId: string,
      input: HarnessForkIn = {},
      signal?: AbortSignal,
    ) =>
      getApi().post(`${session}/fork`, {
        path: at(sessionId),
        body: input,
        signal,
      }),
    rename: (sessionId: string, title: string, signal?: AbortSignal) =>
      getApi().patch(session, {
        path: at(sessionId),
        body: { title },
        signal,
      }),
    patchSession: (
      sessionId: string,
      input: HarnessSessionPatchIn,
      signal?: AbortSignal,
    ) => getApi().patch(session, { path: at(sessionId), body: input, signal }),
    deleteSession: async (sessionId: string, signal?: AbortSignal) => {
      await getApi().delete(session, { path: at(sessionId), signal });
    },
    markRead: async (sessionId: string, signal?: AbortSignal) => {
      await getApi().post(`${session}/read`, { path: at(sessionId), signal });
    },
    markUnread: async (sessionId: string, signal?: AbortSignal) => {
      await getApi().post(`${session}/unread`, { path: at(sessionId), signal });
    },
    steer: (sessionId: string, prompt: string, signal?: AbortSignal) =>
      getApi().post(`${session}/steer`, {
        path: at(sessionId),
        body: { prompt },
        signal,
      }),
    withdraw: (sessionId: string, steerId: string, signal?: AbortSignal) =>
      getApi().delete(`${session}/steer/{steer_id}`, {
        path: { session_id: sessionId, steer_id: steerId },
        signal,
      }),
    scheduleMessage: (
      sessionId: string,
      input: HarnessScheduledMessageIn,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${session}/scheduled-messages`, {
        path: at(sessionId),
        body: input,
        signal,
      }),
    rescheduleMessage: (
      sessionId: string,
      messageId: string,
      sendAt: string,
      signal?: AbortSignal,
    ) =>
      getApi().patch(scheduled, {
        path: { session_id: sessionId, message_id: messageId },
        body: { send_at: sendAt },
        signal,
      }),
    withdrawScheduledMessage: (
      sessionId: string,
      messageId: string,
      signal?: AbortSignal,
    ) =>
      getApi().delete(scheduled, {
        path: { session_id: sessionId, message_id: messageId },
        signal,
      }),
    sendScheduledMessage: (
      sessionId: string,
      messageId: string,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${scheduled}/send`, {
        path: { session_id: sessionId, message_id: messageId },
        signal,
      }),
    dismissNotice: async (
      sessionId: string,
      messageId: string,
      signal?: AbortSignal,
    ) => {
      await getApi().post(`${message}/notice-dismiss`, {
        path: { session_id: sessionId, message_id: messageId },
        signal,
      });
    },
    resolvePermission: (
      sessionId: string,
      permission: HarnessPermissionRequest,
      response: HarnessPermissionResponse,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${session}/permissions/{request_id}`, {
        path: { session_id: sessionId, request_id: permission.request_id },
        body: { response },
        signal,
      }),
    resolveQuestion: (
      sessionId: string,
      requestId: string,
      answers: string[],
      reject = false,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${session}/questions/{question_id}`, {
        path: { session_id: sessionId, question_id: requestId },
        body: { answers, reject },
        signal,
      }),
    setMode: (
      sessionId: string,
      mode: HarnessSessionMode,
      signal?: AbortSignal,
    ) =>
      getApi().patch(`${session}/mode`, {
        path: at(sessionId),
        body: { mode },
        signal,
      }),
    listEngines: (signal?: AbortSignal) =>
      getApi().get("/harness/engines/", { signal }),
    listEngineModels: (engineId: string, signal?: AbortSignal) =>
      getApi().get("/harness/engines/{engine_id}/models/", {
        path: { engine_id: engineId },
        signal,
      }),
    listAgentConfigs: (signal?: AbortSignal) =>
      getApi().get("/agent-configs/", { signal }),
    saveAgentConfigs: (configs: AgentConfigInput[], signal?: AbortSignal) =>
      getApi().put("/agent-configs/", { body: { configs }, signal }),
    listRecentModels: (signal?: AbortSignal) =>
      getApi().get("/recent-models/", { signal }),
    saveRecentModel: (
      model: string,
      effort = "",
      signal?: AbortSignal,
      selection: Partial<Pick<RecentModelUsage, "harness_id" | "mode">> = {},
    ) =>
      getApi().put("/recent-models/", {
        body: { model, effort, ...selection },
        signal,
      }),
    getDefaultConfig: (signal?: AbortSignal) =>
      getApi().get("/provider-config/", { signal }),
    saveDefaultConfig: (config: ProviderConfigInput, signal?: AbortSignal) =>
      getApi().put("/provider-config/", { body: config, signal }),
  };
}
