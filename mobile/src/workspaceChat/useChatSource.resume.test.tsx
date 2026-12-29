/** What an app that was ended left on its way, up to the server's answer. */
import { renderHook, waitFor } from "@testing-library/react-native";
import { createClient, type OpenCuriaClient } from "@opencuria/client/client";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import type { SavedDraft } from "../offline/offlineStore";
import type { ChatController } from "../state/chat/chatController";
import type { ChatControllerOptions } from "../state/chat/chatStore";
import type { MessageServer } from "../state/messageOutbox";
import { showToast } from "../ui/toast";
import { useChatSource } from "./useChatSource";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

/** The drafts file of the account on this device. */
const mockDevice: { drafts: SavedDraft[] } = { drafts: [] };
jest.mock("../offline/offlineStore", () => ({
  offlineStore: () => ({
    // Another object after each start of the app, as from the real store.
    account: (scope: string) => ({
      scope,
      loadDrafts: () => Promise.resolve(mockDevice.drafts),
      saveDrafts: (drafts: SavedDraft[]) => {
        mockDevice.drafts = drafts;
        return Promise.resolve();
      },
    }),
  }),
}));

/** The controller's part in this: it hands the outbox the client's server. */
jest.mock("../state/chat/chatController", () => ({
  ChatController: class {
    readonly client: OpenCuriaClient;
    readonly options: Required<ChatControllerOptions>;
    constructor(
      ...[client, options]: [OpenCuriaClient, Required<ChatControllerOptions>]
    ) {
      this.client = client;
      this.options = options;
    }
    subscribe = () => () => undefined;
    getSnapshot = () => mockChat;
    resumeMessages(...callbacks: Parameters<ChatController["resumeMessages"]>) {
      return this.options.outbox().resume(
        {
          harness: this.client.harness,
          knowsMessageIds: this.options.knowsMessageIds,
          isGone: () => mockSignedOut.current,
        },
        ...callbacks,
      );
    }
    dispose = () => undefined;
  },
}));
const mockChat = {};
/** Whether the sign-in the app started with is over. */
const mockSignedOut = { current: false };

interface Received {
  path: string;
  prompt: string;
  id: string;
}
type Reply = [status: number, body: object];

/**
 * A server whose replies the test gives; `received` lists its messages. It
 * answers nothing before it is `reached`.
 */
function server(
  reply: (message: Received) => Promise<Reply> | Reply,
  reached: Promise<void> = Promise.resolve(),
) {
  const received: Received[] = [];
  const client = createClient({
    apiBaseUrl: "https://a.test/api/v1",
    wsBaseUrl: "https://a.test",
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: jest.fn(),
    getOrganizationId: () => "org",
    onAuthenticationExpired: jest.fn(),
    fetch: async (input, init) => {
      const url = input instanceof Request ? input.url : input.toString();
      const path = url.replace("https://a.test/api/v1", "");
      await reached;
      if (path === "/version/" || typeof init?.body !== "string")
        return Response.json({ version: "1.5", major: 1 });
      const body = JSON.parse(init.body) as Record<string, string>;
      const message = {
        path,
        prompt: body["prompt"] ?? "",
        id: body["client_message_id"] ?? "",
      };
      received.push(message);
      const [status, answer] = await reply(message);
      return Response.json(answer, { status });
    },
  });
  return { client, received };
}

/** Starts the app for the signed-in user. */
function startApp(
  client: OpenCuriaClient,
  onResumed?: Parameters<typeof useChatSource>[0]["onResumed"],
) {
  return renderHook(() =>
    useChatSource({
      client,
      organizationId: "org",
      userId: 7,
      offline: false,
      registerResource: () => () => undefined,
      ...(onResumed ? { onResumed } : {}),
    }),
  );
}

const messageServer = (client: OpenCuriaClient): MessageServer => ({
  harness: client.harness,
  knowsMessageIds: () => Promise.resolve(true),
  isGone: () => false,
});

const MESSAGES = [
  {
    kind: "create",
    workspaceId: "ws",
    input: { prompt: "New chat", model: "m1" },
  },
  { kind: "send", sessionId: "open", input: { prompt: "Go on", model: "m2" } },
  { kind: "steer", sessionId: "busy", input: { prompt: "Also this" } },
  {
    kind: "steer",
    sessionId: "ended",
    input: { prompt: "One more", model: "m3" },
  },
  { kind: "steer", sessionId: "known", input: { prompt: "Taken before" } },
  {
    kind: "edit",
    sessionId: "changed",
    messageId: "m1",
    input: { prompt: "Rather this", model: "m4" },
  },
  { kind: "send", sessionId: "closed", input: { prompt: "Refused" } },
] as const;

/** The app ends while `MESSAGES` are at the server, without an answer. */
async function leaveMessages(): Promise<Received[]> {
  let answer: (reply: Reply) => void = () => undefined;
  const reply = new Promise<Reply>((resolve) => {
    answer = resolve;
  });
  const { client, received } = server(() => reply);
  const app = startApp(client);
  const { outbox } = app.result.current.drafts;
  outbox.hold("files", "With a picture");
  const deliveries = MESSAGES.map((message) =>
    outbox.deliver<unknown>(messageServer(client), message, (delivery) =>
      message.kind === "steer"
        ? delivery.steer(message)
        : delivery.turn(message),
    ),
  );
  await waitFor(() => {
    expect(received).toHaveLength(MESSAGES.length);
  });
  const written = mockDevice.drafts;
  // What the ended app would have learned reaches neither it nor the device.
  answer([400, { code: "gone", detail: "Gone." }]);
  await Promise.allSettled(deliveries);
  app.unmount();
  mockDevice.drafts = written;
  return [...received];
}

beforeEach(() => {
  mockDevice.drafts = [];
  mockSignedOut.current = false;
  jest.mocked(showToast).mockClear();
});

it("sends each message under its id again and tells which chats run", async () => {
  const left = await leaveMessages();
  const { client, received } = server(({ path }) => {
    if (path.includes("/closed/"))
      return [403, { code: "forbidden", detail: "Not your chat." }];
    if (path === "/harness/sessions/ended/steer")
      return [409, { code: "no_active_run", detail: "No run." }];
    if (path === "/harness/sessions/known/steer")
      return [409, { code: "message_already_sent", detail: "It ran." }];
    if (path === "/harness/sessions/busy/steer")
      return [200, { id: "steer", content: "", created_at: "" }];
    const [, id = "new"] = /sessions\/(\w+)\//.exec(path) ?? [];
    return [200, buildHarnessSession({ id })];
  });
  const running: [string, string][] = [];
  const app = startApp(client, (chat, model) => running.push([chat.id, model]));
  await waitFor(() => {
    expect(showToast).toHaveBeenCalled();
  });

  // A steer whose run is over becomes the chat's next message.
  const again = received.filter(
    ({ path }) => path !== "/harness/sessions/ended/message",
  );
  expect(again).toEqual(left);
  expect(received).toHaveLength(MESSAGES.length + 1);
  expect(new Set(left.map(({ id }) => id)).size).toBe(MESSAGES.length);
  expect(running).toEqual([
    ["new", "m1"],
    ["open", "m2"],
    ["ended", "m3"],
    ["changed", "m4"],
  ]);

  // The refused text and the one whose files were never sent come back.
  expect(jest.mocked(showToast).mock.calls).toEqual([
    [{ title: "Message not sent", message: "Not your chat.", tone: "error" }],
  ]);
  const { outbox } = app.result.current.drafts;
  expect(outbox.takeBack("closed").text).toBe("Refused");
  expect(outbox.takeBack("files").text).toBe("With a picture");
  // Its id stays noted: the same text sent again soon is the same message.
  await waitFor(() => {
    expect(mockDevice.drafts.map(({ key }) => key)).toEqual([
      "unsent-message-closed",
    ]);
  });
  app.unmount();
});

it("leaves the texts to the user when the server is reached much later", async () => {
  await leaveMessages();
  let reach: () => void = () => undefined;
  const reached = new Promise<void>((resolve) => {
    reach = resolve;
  });
  const { client, received } = server(
    () => [200, buildHarnessSession({})],
    reached,
  );
  const app = startApp(client);
  const { outbox } = app.result.current.drafts;
  await waitFor(() => {
    expect(outbox.sending("open")).toHaveLength(1);
  });
  const later = Date.now() + 60 * 60_000;
  const clock = jest.spyOn(Date, "now").mockReturnValue(later);
  reach();
  await waitFor(() => {
    expect(outbox.takeBack("closed").text).toBe("Refused");
  });
  clock.mockRestore();
  expect(received).toEqual([]);
  expect(showToast).toHaveBeenCalledTimes(MESSAGES.length);
  expect(showToast).toHaveBeenCalledWith({
    title: "Message not sent",
    message: "The message was not sent in time. Your text is kept.",
    tone: "error",
  });
  expect(outbox.takeBack("open").text).toBe("Go on");
  expect(outbox.takeBack("known").text).toBe("Taken before");
  app.unmount();
});

it("keeps the messages for the account's next sign-in when this one ends", async () => {
  const left = await leaveMessages();
  const offline = server(() => {
    mockSignedOut.current = true;
    return [401, { detail: "Signed out." }];
  });
  const app = startApp(offline.client);
  await waitFor(() => {
    expect(
      app.result.current.drafts.outbox
        .sending("open")
        .map((row) => row.content),
    ).toEqual(["Go on"]);
  });
  app.unmount();
  expect(showToast).not.toHaveBeenCalled();

  mockSignedOut.current = false;
  const { client, received } = server(() => [200, buildHarnessSession({})]);
  const next = startApp(client);
  await waitFor(() => {
    expect(received).toEqual(left);
  });
  next.unmount();
});
