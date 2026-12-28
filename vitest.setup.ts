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
 *
 * It also keeps every test of the file to its collected `fails` mark and
 * every suite to its collected tests, and fails a test table (`each`,
 * `for`) that registers no test: the ways a test hides from vitest.notRun.ts
 * while the file runs.
 */
import { format } from "node:util";
import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  test,
  vi,
  TestRunner,
  type RunnerTestCase,
  type RunnerTestFile,
  type RunnerTestSuite,
} from "vitest";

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

const EXPECTED_FAILURE =
  "A test marked to fail passes when it fails, so a broken behaviour would pass: write a test that passes (vitest.notRun.ts).";

/**
 * Keeps a test's `fails` mark as collected, which the not-run reporter
 * reads: a mark set while the file runs (`context.task.fails = true` in the
 * test, a hook or an `onTestFailed` handler, or on another test) would turn
 * a failure into a pass unseen. Setting it throws, so that test fails, and
 * the property cannot be redefined.
 */
function lockExpectedFailure(testCase: RunnerTestCase): void {
  const collected = testCase.fails;
  Object.defineProperty(testCase, "fails", {
    configurable: false,
    enumerable: true,
    get: () => collected,
    set: (value: unknown) => {
      if (value !== undefined && value !== false)
        throw new Error(EXPECTED_FAILURE);
    },
  });
}

/**
 * Keeps a suite's tests as collected, each to its `fails` mark: the list
 * cannot change (`suite.tasks[i] = { ...task, fails: true }` would run a
 * copy marked to fail in the test's place), nor the suite get another one.
 */
function lockTasks(suite: RunnerTestFile | RunnerTestSuite): void {
  for (const task of suite.tasks)
    if (task.type === "suite") lockTasks(task);
    else lockExpectedFailure(task);
  Object.defineProperty(suite, "tasks", {
    configurable: false,
    enumerable: true,
    writable: false,
    value: Object.freeze(suite.tasks),
  });
}

// The setup's hook comes first, before any hook or test of the file runs.
const file = TestRunner.getCurrentSuite().file;
beforeAll(() => {
  lockTasks(file);
});

type Callable = (...values: unknown[]) => unknown;

function isCallable(value: unknown): value is Callable {
  return typeof value === "function";
}

const GUARDED = Symbol.for("opencuria.vitest.tableGuard");

/** `each`/`for` of the test API, failing like Jest's on an empty table. */
function guardedTable(table: Callable, name: string): Callable {
  function guarded(this: unknown, ...rows: unknown[]): unknown {
    const register: unknown = Reflect.apply(table, this, rows);
    if (!isCallable(register)) return register;
    return (...registration: unknown[]): void => {
      const { tasks } = TestRunner.getCurrentSuite();
      const before = tasks.length;
      Reflect.apply(register, undefined, registration);
      if (tasks.length === before)
        throw new Error(
          `${name}(...) got an empty table: it registers no test, and no runner reports a test it never got. Give it at least one case.`,
        );
    };
  }
  return Object.assign(guarded, { [GUARDED]: true });
}

/**
 * A test or suite table that registers nothing (`it.each(rows)` over rows
 * that are empty where the tests run) hides its tests from every runner and
 * reporter: Vitest registers no test for an empty table (Jest throws). The
 * API's chains (`it.concurrent`, `describe.skip`) copy their members from
 * its base function (`fn`) when they are made, so guarding the API and its
 * base guards every chain.
 */
function guardTables(api: object, name: string): void {
  const base: unknown = Reflect.get(api, "fn");
  const holders = isCallable(base) ? [api, base] : [api];
  for (const holder of holders)
    for (const member of ["each", "for"]) {
      const table: unknown = Reflect.get(holder, member);
      if (isCallable(table) && !(GUARDED in table))
        Reflect.set(holder, member, guardedTable(table, `${name}.${member}`));
    }
}

guardTables(test, "it");
guardTables(describe, "describe");
