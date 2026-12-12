/**
 * Setup of every Vitest run (vitest.shared.ts): a test fails when it writes
 * to console.error or console.warn; the failure carries the output.
 *
 * The guard puts plain functions, not spies, in place of the two methods, so
 * `vi.restoreAllMocks()` or `vi.resetAllMocks()` cannot take it away: a spy
 * on console wraps the guard, and restoring or resetting that spy hands the
 * calls back to it. A test that expects output gives the method its own
 * implementation (`vi.spyOn(console, "warn").mockImplementation(...)`) and
 * asserts the calls. Every test starts guarded, and each test's check puts
 * the guard back, so output after a check fails the next test, output after
 * the last one the file; after the file's final check a write throws. A test
 * that replaces a method with anything but a spy fails as well, and so does
 * one that leaves a mock that swallows the output (`vi.fn()` without an
 * implementation; a spy that calls through still reaches the guard).
 */
import { format } from "node:util";
import { afterAll, afterEach, beforeEach, vi } from "vitest";

type Guarded = "error" | "warn";

const written: string[] = [];

function guardOf(method: Guarded): (...data: unknown[]) => void {
  return (...data) => {
    written.push(`console.${method}: ${format(...data)}`);
  };
}

const GUARDS: Readonly<Record<Guarded, (...data: unknown[]) => void>> = {
  error: guardOf("error"),
  warn: guardOf("warn"),
};

function guard(): void {
  Object.assign(console, GUARDS);
}

const PROBE = Symbol("console guard probe");

/** Whether the method a mock without an implementation replaced drops its input. */
function swallows(method: string): boolean {
  const current: unknown = Reflect.get(console, method);
  if (typeof current !== "function") return true;
  const before = written.length;
  Reflect.apply(current, console, [PROBE]);
  return written.splice(before).length === 0;
}

/** The guarded methods a test replaced with something that hides output. */
function replaced(): string[] {
  return Object.entries(GUARDS).flatMap(([method, own]) => {
    const current: unknown = Reflect.get(console, method);
    if (current === own) return [];
    if (!vi.isMockFunction(current))
      return [`console.${method} replaced by something other than a spy`];
    if (current.getMockImplementation() === undefined && swallows(method))
      return [`console.${method} is a mock that swallows the output`];
    return [];
  });
}

function check(when: string): void {
  const removed = replaced();
  const found = written.splice(0);
  guard();
  if (removed.length > 0)
    throw new Error(
      `A test removed the console guard ${when}: ${removed.join(", ")}`,
    );
  if (found.length > 0)
    throw new Error(`Unexpected console output ${when}:\n${found.join("\n")}`);
}

guard();

beforeEach(() => {
  guard();
});

afterEach(() => {
  check("during or before this test");
});

/** Output nothing checks any more: written after the file's final check. */
function lateGuardOf(method: Guarded): (...data: unknown[]) => void {
  return (...data) => {
    throw new Error(
      `Unexpected console output after the last test: console.${method}: ${format(...data)}`,
    );
  };
}

afterAll(() => {
  check("after the last test");
  Object.assign(console, {
    error: lateGuardOf("error"),
    warn: lateGuardOf("warn"),
  });
});

/**
 * A test marked to fail while it runs (`context.task.fails = true`, which
 * the not-run reporter cannot see: it reads the mark as collected) would
 * pass by failing. Each test's last finish hook clears the mark and fails
 * the test instead.
 */
beforeEach((context) => {
  context.onTestFinished(() => {
    if (context.task.fails !== true) return;
    Object.assign(context.task, { fails: false });
    throw new Error(
      "A test marked to fail passes when it fails, so a broken behaviour would pass: write a test that passes (vitest.notRun.ts).",
    );
  });
});
