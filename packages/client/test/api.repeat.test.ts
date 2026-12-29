import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiRequestError,
  isGone,
  isNoActiveRun,
  isRefused,
  isUnanswered,
  isUnreached,
  unlessSent,
} from "../src/api";
import { ConnectionError } from "../src/connection";
import {
  apiSession,
  hangingFetch,
  jsonResponse,
  recordingFetch,
  type RecordedCall,
} from "./testUtils";

/** What a gateway answers without a server behind it. */
function badGateway(status = 502): Response {
  return new Response("<html>Bad Gateway</html>", { status });
}

function networkError(): never {
  throw new TypeError("Failed to fetch");
}

/** What `fetch` throws in an app of Expo: no `TypeError`. */
function expoNetworkError(): never {
  throw new Error("fetch failed: The network connection was lost.");
}

/** Answers with `first` in turn, then with `{ok: true}`. */
function answering(...first: ((call: RecordedCall) => Response)[]) {
  const left = [...first];
  return recordingFetch(
    (call) => left.shift()?.(call) ?? jsonResponse({ ok: true }),
  );
}

const MESSAGE = { prompt: "Hi", client_message_id: "m-1" };

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("classification of failures", () => {
  it.each([
    ["no server", new ConnectionError(), true, true],
    ["a gateway's 502", new ApiRequestError(502, "Unknown error"), true, true],
    ["a gateway's 504", new ApiRequestError(504, "Unknown error"), true, true],
    [
      "the server's own 503",
      new ApiRequestError(503, "The runner is offline.", "runner_offline"),
      true,
      false,
    ],
    ["the deadline", new ApiRequestError(0, "", "timeout"), true, false],
    ["a refusal", new ApiRequestError(409, "Busy", "conflict"), false, false],
    ["a server error", new ApiRequestError(500, "Oops"), false, false],
    ["another error", new Error("Oops"), false, false],
    ["no error", "text", false, false],
  ])("tells for %s what is known", (_name, error, unanswered, unreached) => {
    expect(isUnanswered(error)).toBe(unanswered);
    expect(isUnreached(error)).toBe(unreached);
  });

  it("knows that the run ended", () => {
    const refusal = (code: string) => new ApiRequestError(409, "No.", code);
    expect(isNoActiveRun(refusal("no_active_run"))).toBe(true);
    expect(isNoActiveRun(refusal("conflict"))).toBe(false);
    expect(isNoActiveRun(new Error("no_active_run"))).toBe(false);
  });

  it.each([
    ["gone", new ApiRequestError(404, "Not found"), true, false],
    ["refused", new ApiRequestError(409, "Busy", "conflict"), false, true],
    ["unanswered", new ApiRequestError(0, "", "timeout"), false, false],
    ["failed", new ApiRequestError(500, "Oops"), false, false],
    ["another error", new Error("Not found"), false, false],
  ])("knows what stays as it is: %s", (_name, error, gone, refused) => {
    expect(isGone(error)).toBe(gone);
    expect(isRefused(error)).toBe(refused);
  });

  it("takes a message that is there already for delivered", async () => {
    const refusal = (code: string) => new ApiRequestError(409, "No.", code);
    await expect(unlessSent(Promise.resolve("sent"))).resolves.toBe("sent");
    await expect(
      unlessSent(Promise.reject(refusal("message_already_sent"))),
    ).resolves.toBeNull();
    const conflict = refusal("conflict");
    await expect(unlessSent(Promise.reject(conflict))).rejects.toBe(conflict);
  });
});

describe("repeated reads", () => {
  it("get through once the server is back", async () => {
    const { fetch, calls } = answering(networkError, () => badGateway(503));
    const { api } = apiSession(fetch);
    const answer = api.get("/skills/");
    await vi.advanceTimersByTimeAsync(2_000);
    await expect(answer).resolves.toEqual({ ok: true });
    expect(calls.map(({ method }) => method)).toEqual(["GET", "GET", "GET"]);
  });

  it("outlast a restart behind the gateway, but not every outage", async () => {
    const { fetch, calls } = recordingFetch(() => badGateway());
    const { api } = apiSession(fetch);
    let settled = false;
    const answer = api
      .get("/skills/")
      .catch((error: unknown) => error)
      .finally(() => {
        settled = true;
      });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(10_000);
    await expect(answer).resolves.toMatchObject({ status: 502 });
    expect(calls.length).toBeLessThan(15);
  });

  it("fail within seconds without any connection", async () => {
    const { fetch, calls } = recordingFetch(networkError);
    const { api } = apiSession(fetch);
    const answer = api.get("/skills/").catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(6_000);
    await expect(answer).resolves.toBeInstanceOf(ConnectionError);
    expect(calls).toHaveLength(4);
  });

  it("do not repeat the server's own answers", async () => {
    const { fetch, calls } = recordingFetch(() =>
      jsonResponse({ detail: "Offline", code: "runner_offline" }, 503),
    );
    const { api } = apiSession(fetch);
    await expect(api.get("/skills/")).rejects.toMatchObject({
      code: "runner_offline",
    });
    expect(calls).toHaveLength(1);
  });
});

describe("repeated requests", () => {
  it("send the same again until the server answers", async () => {
    const { fetch, calls } = answering(
      networkError,
      expoNetworkError,
      () => badGateway(),
      // Carried out, but cut off while the server was stopped.
      () => new Response('{"id":"s-', { status: 200 }),
      () => jsonResponse({ detail: "Starting", code: "starting" }, 503),
    );
    const { api } = apiSession(fetch);
    const answer = api.post("/harness/sessions/{session_id}/message", {
      path: { session_id: "s-1" },
      body: MESSAGE,
      repeat: true,
    });
    await vi.advanceTimersByTimeAsync(15_500);
    await expect(answer).resolves.toEqual({ ok: true });
    expect(calls).toHaveLength(6);
    for (const call of calls) expect(call.body).toEqual(MESSAGE);
  });

  it("repeat a try that ran into its deadline", async () => {
    const fetch = hangingFetch();
    const { api } = apiSession(fetch);
    const answer = api
      .post("/harness/sessions/{session_id}/message", {
        path: { session_id: "s-1" },
        body: MESSAGE,
        repeat: true,
        timeoutMs: 1_000,
      })
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(1_600);
    expect(fetch).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(120_000);
    await expect(answer).resolves.toMatchObject({ code: "timeout" });
  });

  it("go out once unless they ask for more", async () => {
    const { fetch, calls } = recordingFetch(() => badGateway());
    const { api } = apiSession(fetch);
    await expect(
      api.post("/harness/sessions/{session_id}/message", {
        path: { session_id: "s-1" },
        body: MESSAGE,
      }),
    ).rejects.toMatchObject({ status: 502 });
    expect(calls).toHaveLength(1);
  });

  it("stop when the user or organization changed meanwhile", async () => {
    const { fetch, calls } = recordingFetch(() => badGateway());
    const { api, session } = apiSession(fetch);
    const answer = api
      .post("/harness/sessions/{session_id}/message", {
        path: { session_id: "s-1" },
        body: MESSAGE,
        repeat: true,
      })
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(0);
    session.organization = "org-b";
    await vi.advanceTimersByTimeAsync(120_000);
    await expect(answer).resolves.toMatchObject({ status: 502 });
    expect(calls.map(({ organization }) => organization)).toEqual(["org-a"]);
  });
});
