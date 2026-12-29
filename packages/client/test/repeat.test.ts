import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  REPEAT_MESSAGE,
  REPEAT_READ,
  REPEAT_UPLOAD,
  repeatRequest,
} from "../src/repeat";

/** A request that fails with `failures` in turn and then answers "done". */
function requestFailing(...failures: unknown[]) {
  const left = [...failures];
  return vi.fn(() =>
    left.length > 0
      ? Promise.reject(left.shift() as Error)
      : Promise.resolve("done"),
  );
}

const LOST = new Error("lost");
const POLICY = { delays: [1_000, 2_000] };

beforeEach(() => {
  vi.useFakeTimers();
  // The full pause: nothing is taken off.
  vi.spyOn(Math, "random").mockReturnValue(0);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("repeatRequest", () => {
  it("sends an answered request once", async () => {
    const request = requestFailing();
    await expect(repeatRequest(request, POLICY, () => true)).resolves.toBe(
      "done",
    );
    expect(request).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("waits for the policy's pauses between the tries", async () => {
    const request = requestFailing(LOST, LOST);
    const result = repeatRequest(request, POLICY, () => true);
    await vi.advanceTimersByTimeAsync(999);
    expect(request).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(request).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(2_000);
    await expect(result).resolves.toBe("done");
    expect(request).toHaveBeenCalledTimes(3);
  });

  it("shortens each pause at random by up to half", async () => {
    vi.spyOn(Math, "random").mockReturnValue(1);
    const request = requestFailing(LOST);
    const result = repeatRequest(request, POLICY, () => true);
    await vi.advanceTimersByTimeAsync(500);
    await expect(result).resolves.toBe("done");
  });

  it("fails with the last error once the tries are used up", async () => {
    const last = new Error("still lost");
    const request = requestFailing(LOST, LOST, last);
    const result = repeatRequest(request, POLICY, () => true).catch(
      (error: unknown) => error,
    );
    await vi.runAllTimersAsync();
    await expect(result).resolves.toBe(last);
    expect(request).toHaveBeenCalledTimes(3);
  });

  it("begins no try after the policy's time", async () => {
    const request = requestFailing(LOST, LOST);
    const result = repeatRequest(
      request,
      { ...POLICY, withinMs: 2_500 },
      () => true,
    ).catch((error: unknown) => error);
    await vi.runAllTimersAsync();
    await expect(result).resolves.toBe(LOST);
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("leaves a refusal alone", async () => {
    const refusal = new Error("refused");
    const request = requestFailing(LOST, refusal);
    const result = repeatRequest(
      request,
      POLICY,
      (error) => error === LOST,
    ).catch((error: unknown) => error);
    await vi.runAllTimersAsync();
    await expect(result).resolves.toBe(refusal);
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("does not try again when the reason is gone after the pause", async () => {
    let wanted = true;
    const request = requestFailing(LOST);
    const result = repeatRequest(request, POLICY, () => wanted).catch(
      (error: unknown) => error,
    );
    await vi.advanceTimersByTimeAsync(500);
    wanted = false;
    await vi.runAllTimersAsync();
    await expect(result).resolves.toBe(LOST);
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("ends a pause on abort; the request then tells the reason", async () => {
    const controller = new AbortController();
    const reason = new Error("The user left.");
    const request = vi.fn(() =>
      Promise.reject(controller.signal.aborted ? reason : LOST),
    );
    const result = repeatRequest(
      request,
      POLICY,
      () => true,
      controller.signal,
    ).catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(100);
    controller.abort(reason);
    await vi.advanceTimersByTimeAsync(0);
    await expect(result).resolves.toBe(reason);
    expect(request).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("repeat policies", () => {
  it.each([
    ["message", REPEAT_MESSAGE, 90_000],
    ["read", REPEAT_READ, 40_000],
    ["file", REPEAT_UPLOAD, 25_000],
  ])(
    "outlast the restart of a server with a %s",
    (_name, { delays, withinMs = Infinity }, atLeast) => {
      // Even when chance shortens every pause to its half.
      const shortest = delays.reduce((sum, delay) => sum + delay / 2, 0);
      expect(Math.min(shortest, withinMs)).toBeGreaterThanOrEqual(atLeast);
    },
  );
});
