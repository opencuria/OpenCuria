// Every Jest test of mobile runs as a test (both projects of jest.config.cjs),
// whatever syntax made it otherwise.
//
// Jest reports a skipped or todo test without failing the run, and counts a
// `failing` test that fails as passed, so a broken behaviour would pass:
//
// - Jest loads this module as a reporter (`reporters`): the run fails when a
//   test ends skipped (skip, x*, describe.skip, .only elsewhere) or todo. It
//   reads the results, not the source, so an alias of the test API, the
//   global object or `@jest/globals` hide nothing. A run filtered by test
//   name (`-t`) skips the other tests on purpose; todo tests still fail it.
// - setup.cjs calls forbidExpectedFailures(globalThis) before every test
//   file: every `failing` of the global test functions (`test.failing`,
//   `it.only.failing`, `test.concurrent.failing`, `xit.failing`, `.each`)
//   throws, which fails the file. The test API is the same functions
//   wherever a test gets it from (`@jest/globals`, an alias). Its
//   lockExpectedFailures(globalThis) keeps every test's record to that: a
//   record marked `failing` while the file was collected fails the file, and
//   setting the mark while the file runs throws.
const { relative } = require("node:path");

const MESSAGE =
  "A `failing` test passes when it fails, so a broken behaviour would pass: write a test that passes (test/setup.notRun.cjs).";

/** A stand-in for `failing` (and its `each`) that fails the test file. */
function expectedFailure() {
  const banned = () => {
    throw new Error(MESSAGE);
  };
  banned.each = () => banned;
  return banned;
}

/** Keeps a test record's `failing` mark as collected: setting it throws. */
function lockFailing(record) {
  const collected = record.failing;
  Object.defineProperty(record, "failing", {
    configurable: false,
    enumerable: true,
    get: () => collected,
    set: (value) => {
      if (value !== undefined && value !== false) throw new Error(MESSAGE);
    },
  });
}

class NotRunReporter {
  constructor(globalConfig) {
    this.rootDir = globalConfig.rootDir;
    this.filtered = Boolean(globalConfig.testNamePattern);
    this.problems = [];
  }

  /**
   * Replaces every `failing` function among the functions `scope` holds,
   * down to `test.concurrent.only.failing`; getters are never called.
   */
  static forbidExpectedFailures(scope) {
    const visit = (holder, depth) => {
      const properties = Object.entries(
        Object.getOwnPropertyDescriptors(holder),
      );
      for (const [key, { value, writable }] of properties) {
        if (typeof value !== "function") continue;
        if (key === "failing" && writable) holder[key] = expectedFailure();
        else if (depth < 3) visit(value, depth + 1);
      }
    };
    visit(scope, 0);
  }

  /**
   * Keeps every test of the file from a `failing` mark. Jest gives a test no
   * handle on its record, but jest-circus keeps its state on the global
   * object, where code could reach a record and mark it. No test registers
   * with the mark (forbidExpectedFailures), so a marked record was written
   * while the file was collected: the root hook fails the file then, and
   * locks every record before any test runs.
   */
  static lockExpectedFailures(scope) {
    const state = Object.getOwnPropertySymbols(scope).find(
      (symbol) => symbol.description === "JEST_STATE_SYMBOL",
    );
    if (state === undefined)
      throw new Error(
        "jest-circus keeps its state elsewhere now: update lockExpectedFailures (test/setup.notRun.cjs).",
      );
    const lock = (block) => {
      for (const child of block.children)
        if (child.type !== "test") lock(child);
        else if (child.failing) throw new Error(MESSAGE);
        else lockFailing(child);
    };
    scope.beforeAll(() => {
      lock(scope[state].rootDescribeBlock);
    });
  }

  onTestResult(_test, testResult) {
    const file = relative(this.rootDir, testResult.testFilePath);
    for (const { fullName, status } of testResult.testResults) {
      if (status === "todo") this.problems.push(`${file} > ${fullName}: todo`);
      else if (status !== "passed" && status !== "failed" && !this.filtered)
        this.problems.push(
          `${file} > ${fullName}: ${status} (skip, x*, describe.skip or .only elsewhere)`,
        );
    }
  }

  onRunComplete() {
    if (this.problems.length === 0) return;
    process.stderr.write(
      [
        "",
        `Every test must run (test/setup.notRun.cjs); ${this.problems.length} do not:`,
        ...this.problems.map((problem) => `  ${problem}`),
        "",
        "",
      ].join("\n"),
    );
  }

  getLastError() {
    if (this.problems.length === 0) return undefined;
    return new Error(`${this.problems.length} tests did not run`);
  }
}

module.exports = NotRunReporter;
