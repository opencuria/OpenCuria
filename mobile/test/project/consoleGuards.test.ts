import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import {
  MOBILE,
  expoJestRun,
  jestRun,
  removeProjects,
  vitestRun,
} from "./testRuns.fixtures";

/**
 * The console guards fail a test that writes to console.error or
 * console.warn, also when it hides the output behind a mock or writes after
 * the last test: vitest.setup.ts (every Vitest config) and
 * test/setup.console.cjs (both Jest projects), each in a real run over
 * throwaway test files.
 */
afterEach(removeProjects);

/** A Jest setup file that installs the guard as test/setup.cjs does. */
function jestGuard(): string {
  const guard = join(MOBILE, "test/setup.console.cjs");
  return `require(${JSON.stringify(guard)}).guardConsole();\n`;
}

describe("Vitest (vitest.setup.ts)", () => {
  it.each([
    [
      "writes to console.error",
      `it("writes", () => { console.error("boom"); });\n`,
      "Unexpected console output during or before this test:\nconsole.error: boom",
    ],
    [
      "swallows the output with a bare mock",
      `it("hides", () => { Object.assign(console, { error: vi.fn() }); console.error("x"); });\n`,
      "console.error is a mock that swallows the output",
    ],
    [
      "replaces console.warn with a plain function",
      `it("replaces", () => { console.warn = () => {}; });\n`,
      "console.warn replaced by something other than a spy",
    ],
    [
      "writes after the last test",
      `afterAll(() => { console.warn("late"); });\nit("passes", () => { expect(1).toBe(1); });\n`,
      "console.warn: late",
    ],
  ])("fails a file that %s", async (_label, code, message) => {
    const run = await vitestRun({ "console.test.mjs": code });

    expect(run.failed).toBe(true);
    expect(run.output).toContain(message);
  });

  it("passes a test that expects its output through a spy", async () => {
    const run = await vitestRun({
      "spied.test.mjs": `it("expects", () => {
  const spy = vi.spyOn(console, "error").mockImplementation(() => {});
  console.error("expected");
  expect(spy).toHaveBeenCalledWith("expected");
});
`,
    });

    expect(run).toMatchObject({ failed: false });
  });
});

describe("Jest (test/setup.console.cjs)", () => {
  it.each([
    [
      "writes to console.error",
      `test("writes", () => { console.error("boom"); });\n`,
      "console.error: boom",
    ],
    [
      "leaves a spy without an implementation",
      `test("resets", () => { jest.spyOn(console, "warn").mockReset(); console.warn("x"); });\n`,
      "console.warn is a spy without an implementation",
    ],
    [
      "writes in a root afterAll, after the guard's last check",
      `afterAll(() => { console.error("late"); });\ntest("passes", () => { expect(1).toBe(1); });\n`,
      "Unexpected console output after the last test: console.error: late",
    ],
  ])("fails a file that %s", async (_label, code, message) => {
    const run = await jestRun({ "console.test.cjs": code }, [], jestGuard());

    expect(run.failed).toBe(true);
    expect(run.output).toContain(message);
  });

  it("passes a test that expects its output through a spy", async () => {
    const run = await jestRun(
      {
        "spied.test.cjs": `test("expects", () => {
  const spy = jest.spyOn(console, "error").mockImplementation(() => {});
  console.error("expected");
  expect(spy).toHaveBeenCalledWith("expected");
});
`,
      },
      [],
      jestGuard(),
    );

    expect(run).toMatchObject({ failed: false });
  });
});

/**
 * A screen whose effect updates its state on the next turn of the event loop
 * (setImmediate), as a FlatList's batched cell update does on a timer.
 * `wait` lets the test itself yield to that turn while the screen is mounted.
 */
function lateUpdate(wait: boolean): string {
  return `import { useEffect, useState } from "react";
import { Text } from "react-native";
import { render } from "@testing-library/react-native";

function Late() {
  const [count, setCount] = useState(0);
  useEffect(() => {
    setImmediate(() => {
      setCount(1);
    });
  }, []);
  return <Text>{count}</Text>;
}

it("renders a screen that updates on the next turn", async () => {
  render(<Late />);
  ${wait ? "await new Promise((resolve) => setImmediate(resolve));" : ""}
});

it("passes", () => {
  expect(1).toBe(1);
});
`;
}

describe("Jest with Testing Library (test/setup.cjs)", () => {
  it(
    "passes a screen that renders while Testing Library's cleanup waits to unmount it",
    { timeout: 120_000 },
    async () => {
      const run = await expoJestRun({ "late.test.tsx": lateUpdate(false) });

      expect(run).toMatchObject({ failed: false });
    },
  );

  it(
    "still fails a test whose screen renders outside act while it runs",
    { timeout: 120_000 },
    async () => {
      const run = await expoJestRun({ "late.test.tsx": lateUpdate(true) });

      expect(run.failed).toBe(true);
      expect(run.output).toContain(
        "console.error: An update to Late inside a test was not wrapped in act(...)",
      );
    },
  );
});
