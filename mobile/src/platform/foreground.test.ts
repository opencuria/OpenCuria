import { afterEach, describe, expect, it, vi } from "vitest";
import { inForegroundFor, watchForeground } from "./foreground";
import { moveApp } from "./test-mocks/react-native";

afterEach(() => {
  moveApp("active");
  vi.useRealTimers();
});

/** Whether `promise` settled by now. */
async function settled(promise: Promise<void>): Promise<boolean> {
  const done = vi.fn();
  void promise.then(done);
  await Promise.resolve();
  await Promise.resolve();
  return done.mock.calls.length > 0;
}

it("notices that the app was in the background and waits for its return", async () => {
  const watch = watchForeground();
  expect(watch.wasAway()).toBe(false);
  await expect(settled(watch.returned())).resolves.toBe(true);

  // A system dialog or the app switcher does not cut connections.
  moveApp("inactive");
  expect(watch.wasAway()).toBe(false);
  moveApp("background");
  expect(watch.wasAway()).toBe(true);
  const returned = watch.returned();
  await expect(settled(returned)).resolves.toBe(false);
  moveApp("active");
  await expect(settled(returned)).resolves.toBe(true);
  expect(watch.wasAway()).toBe(true);
  watch.stop();
});

it("counts a watch that begins in the background as away until stopped", () => {
  moveApp("background");
  const watch = watchForeground();
  expect(watch.wasAway()).toBe(true);
  watch.stop();
  moveApp("active");
  const later = watchForeground();
  later.stop();
  moveApp("background");
  expect(later.wasAway()).toBe(false);
});

describe("inForegroundFor", () => {
  it("runs once after its time on screen", () => {
    vi.useFakeTimers();
    const task = vi.fn();
    inForegroundFor(1000, task);
    vi.advanceTimersByTime(999);
    expect(task).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    moveApp("active");
    vi.advanceTimersByTime(5000);
    expect(task).toHaveBeenCalledTimes(1);
  });

  it("starts over when the app returns, however long it was away", () => {
    vi.useFakeTimers();
    const task = vi.fn();
    inForegroundFor(1000, task);
    vi.advanceTimersByTime(900);
    moveApp("background");
    vi.advanceTimersByTime(60_000);
    moveApp("active");
    vi.advanceTimersByTime(999);
    expect(task).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(task).toHaveBeenCalledTimes(1);
  });

  it("does nothing once cancelled, on screen or away", () => {
    vi.useFakeTimers();
    const task = vi.fn();
    inForegroundFor(1000, task)();
    vi.advanceTimersByTime(1000);
    moveApp("background");
    const cancel = inForegroundFor(1000, task);
    vi.advanceTimersByTime(1000);
    cancel();
    moveApp("active");
    vi.advanceTimersByTime(1000);
    expect(task).not.toHaveBeenCalled();
  });
});
