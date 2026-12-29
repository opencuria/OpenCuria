/** The outbox over the `fetch` of the app, which is Expo's (Jest). */
import { requireNativeModule } from "expo";
import { AppState, type AppStateStatus } from "react-native";
import { harnessMessageIn } from "@opencuria/chat-core/harness";
import { isUnanswered } from "@opencuria/client/api";
import { createClient } from "@opencuria/client/client";
import { ChatDraftStore } from "./chatDrafts";
import type { MessageServer } from "./messageOutbox";

interface NativeRequest {
  start: () => Promise<void>;
}
/** Expo's native part of `fetch` as jest-expo stands in for it. */
const { NativeRequest } = requireNativeModule<{
  NativeRequest: { prototype: NativeRequest };
}>("ExpoFetchModule");

/** Longer than a client repeats a message by itself. */
const LONG = 5 * 60_000;

/** How iOS reports a request it cut: an `Error`, no `TypeError`. */
const cutBySystem = () =>
  Object.assign(new Error("The network connection was lost."), {
    code: "ERR_UNEXPECTED",
  });

/** The app goes to the background and comes back. */
function appStates() {
  const listeners = new Set<(state: AppStateStatus) => void>();
  Object.assign(AppState, { currentState: "active" });
  jest
    .spyOn(AppState, "addEventListener")
    .mockImplementation((_type, listener) => {
      listeners.add(listener);
      return { remove: () => listeners.delete(listener) };
    });
  return (state: AppStateStatus) => {
    Object.assign(AppState, { currentState: state });
    for (const listener of [...listeners]) listener(state);
  };
}

function deliver(store: ChatDraftStore) {
  const client = createClient({
    apiBaseUrl: "https://curia.test/api/v1",
    wsBaseUrl: "https://curia.test",
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: () => undefined,
    getOrganizationId: () => "org",
    onAuthenticationExpired: () => undefined,
  });
  const message = {
    kind: "send" as const,
    sessionId: "s1",
    input: harnessMessageIn("Go on", { model: "m" }),
  };
  const server: MessageServer = {
    harness: client.harness,
    knowsMessageIds: () => Promise.resolve(true),
    isGone: () => false,
  };
  return store.outbox.deliver(server, message, (delivery) =>
    delivery.turn(message),
  );
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
  Object.assign(AppState, { currentState: "active" });
});

describe("a message the system cut in the background", () => {
  it("goes again once the app is back, and counts as unanswered", async () => {
    const moveApp = appStates();
    const start = jest
      .spyOn(NativeRequest.prototype, "start")
      .mockImplementation(() => {
        if (start.mock.calls.length === 1) moveApp("background");
        return Promise.reject(cutBySystem());
      });
    const store = new ChatDraftStore(null);
    const sent = deliver(store).catch((error: unknown) => error);
    await jest.advanceTimersByTimeAsync(LONG);
    // It waits for the app instead of giving the text back.
    const tries = start.mock.calls.length;
    await jest.advanceTimersByTimeAsync(LONG);
    expect(start).toHaveBeenCalledTimes(tries);
    expect(store.outbox.takeBack("s1").text).toBe("");
    moveApp("active");
    await jest.advanceTimersByTimeAsync(LONG);
    const error = await sent;
    expect(start.mock.calls.length).toBeGreaterThan(tries);
    expect(isUnanswered(error)).toBe(true);
    expect(store.outbox.takeBack("s1").text).toBe("Go on");
  });
});
