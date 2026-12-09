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
 * the last one the file. A test that replaces a method with anything but a
 * spy fails as well.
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

/** The guarded methods a test replaced with something other than a spy. */
function replaced(): string[] {
  return Object.entries(GUARDS)
    .filter(([method, own]) => {
      const current: unknown = Reflect.get(console, method);
      return current !== own && !vi.isMockFunction(current);
    })
    .map(([method]) => `console.${method}`);
}

function check(when: string): void {
  const removed = replaced();
  const found = written.splice(0);
  guard();
  if (removed.length > 0)
    throw new Error(
      `A test removed the console guard ${when}: ${removed.join(", ")} ` +
        "replaced by something other than a spy",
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

afterAll(() => {
  check("after the last test");
});
