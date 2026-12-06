import { afterEach, describe, expect, it, vi } from "vitest";
import { postPushRegistration } from "../src/pushProxy";
import { jsonResponse, requestJson, requestUrl } from "./testUtils";

const ORIGIN = "https://push.example.test";

/** A fetch that only settles when it is aborted. */
function neverAnswered(
  _input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  return new Promise((_resolve, reject) => {
    init?.signal?.addEventListener("abort", () => {
      reject(new DOMException("aborted", "AbortError"));
    });
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("push proxy registrations", () => {
  it("posts the registration as JSON and returns status and body", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(() =>
      Promise.resolve(jsonResponse({ handle: "sealed" }, 201)),
    );

    await expect(
      postPushRegistration({
        origin: ORIGIN,
        registration: { token: "t" },
        timeoutMs: 1000,
        fetch,
      }),
    ).resolves.toEqual({ status: 201, body: { handle: "sealed" } });
    const [input, init] = fetch.mock.calls[0] ?? [];
    expect(input && requestUrl(input)).toBe(`${ORIGIN}/v1/registrations`);
    expect(init?.method).toBe("POST");
    expect(init?.headers).toEqual({ "Content-Type": "application/json" });
    expect(requestJson(init)).toEqual({ token: "t" });
  });

  it("uses the global fetch at call time and an empty body for non-JSON", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(() =>
      Promise.resolve(new Response("busy", { status: 429 })),
    );
    vi.stubGlobal("fetch", fetch);

    await expect(
      postPushRegistration({ origin: ORIGIN, registration: {}, timeoutMs: 1 }),
    ).resolves.toEqual({ status: 429, body: {} });
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("aborts a request the proxy does not answer in time", async () => {
    vi.useFakeTimers();
    const fetch = vi.fn<typeof globalThis.fetch>(neverAnswered);

    const reply = postPushRegistration({
      origin: ORIGIN,
      registration: {},
      timeoutMs: 500,
      fetch,
    });
    const settled = expect(reply).rejects.toThrow("aborted");
    await vi.advanceTimersByTimeAsync(500);
    await settled;
  });

  it("rejects when the proxy cannot be reached", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(() =>
      Promise.reject(new TypeError("Network request failed")),
    );

    await expect(
      postPushRegistration({
        origin: ORIGIN,
        registration: {},
        timeoutMs: 1000,
        fetch,
      }),
    ).rejects.toThrow("Network request failed");
  });
});
