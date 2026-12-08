/**
 * Setup of every Vitest run (vitest.shared.ts): a test fails when it writes
 * to console.error or console.warn; the failure carries the output. A test
 * that expects such output gives the method its own implementation
 * (`vi.spyOn(console, "warn").mockImplementation(...)`) and asserts the
 * calls. Every test starts guarded again; output after a test's check fails
 * the next test, output after the last one the file.
 */
import { format } from "node:util";
import { afterAll, afterEach, beforeEach, vi } from "vitest";

const GUARDED = ["error", "warn"] as const;
const written: string[] = [];

function guard(): void {
  for (const method of GUARDED)
    vi.spyOn(console, method)
      .mockClear()
      .mockImplementation((...data: unknown[]) => {
        written.push(`console.${method}: ${format(...data)}`);
      });
}

function check(when: string): void {
  if (written.length === 0) return;
  const found = written.splice(0);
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
