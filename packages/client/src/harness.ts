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
  HarnessSteerIn,
} from "@opencuria/chat-core/harness";
import { randomUuidV4 } from "@opencuria/chat-core/platformRandom";
import type { ApiClient } from "./api";
import { isRepeatable } from "./repeat";
import type { AgentConfigInput } from "@opencuria/chat-core/harnessAgents";
import type {
  HarnessTimeline,
  HarnessTimelineRange,
  ProviderConfigInput,
  RecentModelInput,
} from "./types/harness";

const session = "/harness/sessions/{session_id}" as const;
const message = `${session}/messages/{message_id}` as const;
const scheduled = `${session}/scheduled-messages/{message_id}` as const;
const at = (sessionId: string) => ({ session_id: sessionId });

/** The server makes a change with an id once, however often it arrives. */
function once(): { query: { client_request_id: string }; repeat: true } {
  return { query: { client_request_id: randomUuidV4() }, repeat: true };
}

/** Share chat routes while resolving the caller's current transport and context. */
export function createHarnessApi(getApi: () => ApiClient) {
  return {
    ...sessionsApi(getApi),
    ...turnsApi(getApi),
    ...gatesApi(getApi),
    ...scheduledMessagesApi(getApi),
    ...modelCatalogApi(getApi),
  };
}

/** Sessions of a workspace and the conversation list. */
function sessionsApi(getApi: () => ApiClient) {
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
        repeat: isRepeatable(input),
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
  };
}

/** Turns of a session: messages, timeline, steering and gates. */
function turnsApi(getApi: () => ApiClient) {
  return {
    send: (sessionId: string, input: HarnessMessageIn, signal?: AbortSignal) =>
      getApi().post(`${session}/message`, {
        path: at(sessionId),
        body: input,
        repeat: isRepeatable(input),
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
      getApi().post(`${session}/abort`, {
        path: at(sessionId),
        ...once(),
        signal,
      }),
    edit: (
      sessionId: string,
      messageId: string,
      input: HarnessMessageEditIn,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${message}/edit`, {
        path: { session_id: sessionId, message_id: messageId },
        body: input,
        repeat: isRepeatable(input),
        signal,
      }),
    steer: (sessionId: string, input: HarnessSteerIn, signal?: AbortSignal) =>
      getApi().post(`${session}/steer`, {
        path: at(sessionId),
        body: input,
        repeat: isRepeatable(input),
        signal,
      }),
    withdraw: (sessionId: string, steerId: string, signal?: AbortSignal) =>
      getApi().delete(`${session}/steer/{steer_id}`, {
        path: { session_id: sessionId, steer_id: steerId },
        ...once(),
        signal,
      }),
  };
}

/** Notices and the permission and question gates of a run. */
function gatesApi(getApi: () => ApiClient) {
  return {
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
        ...once(),
        signal,
      }),
    /** Answer a question gate, or reject it (`reject: true`, no answers). */
    resolveQuestion: (
      sessionId: string,
      requestId: string,
      reply: { answers: string[]; reject?: boolean },
      signal?: AbortSignal,
    ) =>
      getApi().post(`${session}/questions/{question_id}`, {
        path: { session_id: sessionId, question_id: requestId },
        body: { answers: reply.answers, reject: reply.reject ?? false },
        ...once(),
        signal,
      }),
  };
}

/** Messages a session sends later. */
function scheduledMessagesApi(getApi: () => ApiClient) {
  return {
    scheduleMessage: (
      sessionId: string,
      input: HarnessScheduledMessageIn,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${session}/scheduled-messages`, {
        path: at(sessionId),
        body: input,
        repeat: isRepeatable(input),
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
        repeat: true,
        signal,
      }),
    /** Not found when it is gone already, as after an answer that got lost. */
    withdrawScheduledMessage: (
      sessionId: string,
      messageId: string,
      signal?: AbortSignal,
    ) =>
      getApi().delete(scheduled, {
        path: { session_id: sessionId, message_id: messageId },
        repeat: true,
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
  };
}

/** Engines, models, agent configurations and recent model choices. */
function modelCatalogApi(getApi: () => ApiClient) {
  return {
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
    saveRecentModel: (used: RecentModelInput, signal?: AbortSignal) =>
      getApi().put("/recent-models/", { body: used, signal }),
    getDefaultConfig: (signal?: AbortSignal) =>
      getApi().get("/provider-config/", { signal }),
    saveDefaultConfig: (config: ProviderConfigInput, signal?: AbortSignal) =>
      getApi().put("/provider-config/", { body: config, signal }),
  };
}
