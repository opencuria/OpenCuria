import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Writable } from "node:stream";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";
import { createVitest } from "vitest/node";
import { sharedTest } from "../../../vitest.shared";

/**
 * Both runners of mobile fail a run in which a test does not run as a test:
 * skipped, todo or passing by failing (Vitest's `fails`, Jest's `failing`),
 * whatever syntax made it so. vitest.notRun.ts (every Vitest config, through
 * vitest.shared.ts) and test/setup.notRun.cjs (both Jest projects) read what
 * the runner collected, so the forms ESLint cannot see (an alias of the test
 * API, the global object, a run-time import) fail too. Each case runs the
 * real runner over throwaway test files.
 */
const REPOSITORY = fileURLToPath(new URL("../../../", import.meta.url));
const MOBILE = join(REPOSITORY, "mobile");
const JEST_GUARD = join(MOBILE, "test/setup.notRun.cjs");

/** Writes `files` to a new directory that resolves the repository's packages. */
async function project(files: Readonly<Record<string, string>>) {
  const root = await mkdtemp(join(tmpdir(), "opencuria-every-test-runs-"));
  await symlink(join(REPOSITORY, "node_modules"), join(root, "node_modules"));
  for (const [name, text] of Object.entries(files))
    await writeFile(join(root, name), text);
  return root;
}

const roots: string[] = [];
afterEach(async () => {
  await Promise.all(
    roots.splice(0).map((root) => rm(root, { recursive: true, force: true })),
  );
});

/** A stream that keeps what is written to it. */
function sink(): { stream: Writable; text: () => string } {
  const chunks: string[] = [];
  const stream = new Writable({
    write(chunk: Buffer, _encoding, done) {
      chunks.push(chunk.toString());
      done();
    },
  });
  return { stream, text: () => chunks.join("") };
}

interface RunResult {
  failed: boolean;
  output: string;
}

/** Runs Vitest with the shared settings over `files`. */
async function vitestRun(
  files: Readonly<Record<string, string>>,
  runtimeSkips: Readonly<Record<string, string>> = {},
  testNamePattern?: string,
): Promise<RunResult> {
  const root = await project(files);
  roots.push(root);
  const out = sink();
  const exitCode = process.exitCode;
  const vitest = await createVitest(
    "test",
    {
      ...sharedTest({ measured: [], runtimeSkips }),
      root,
      config: false,
      cache: false,
      globals: true,
      watch: false,
      include: ["*.test.mjs"],
      ...(testNamePattern === undefined ? {} : { testNamePattern }),
    },
    {},
    { stdout: out.stream, stderr: out.stream },
  );
  try {
    await vitest.start();
  } finally {
    await vitest.close();
  }
  const failed = process.exitCode === 1;
  process.exitCode = exitCode;
  return { failed, output: out.text() };
}

const PASSING = `it("passes", () => { expect(1).toBe(1); });\n`;

describe("Vitest (vitest.notRun.ts through vitest.shared.ts)", () => {
  it("fails on every test that does not run, also through another object", async () => {
    const run = await vitestRun({
      "aliases.test.mjs": `${PASSING}
const actual = await vi.importActual("vitest");
actual.it.fails("an expected failure from importActual", () => { expect(1).toBe(2); });
const scope = globalThis;
scope.it.todo("a todo through the global object");
actual.describe.skip("a skipped suite from importActual", () => {
  it("inside", () => { expect(1).toBe(2); });
});
`,
      "plain.test.mjs": `${PASSING}
it.fails("an expected failure", () => { expect(1).toBe(2); });
it("a fails option", { fails: true }, () => { expect(1).toBe(2); });
it.todo("a todo");
describe.skip("a skipped suite", () => {
  it("inside", () => { expect(1).toBe(2); });
});
it.skip("a skipped test", () => { expect(1).toBe(2); });
it("a skip option", { skip: true }, () => { expect(1).toBe(2); });
it.skipIf(true)("a skipIf", () => { expect(1).toBe(2); });
it("skips itself", (context) => { context.skip(true, "no reason"); });
`,
    });
    expect(run.failed).toBe(true);
    const lines = run.output
      .split("\n")
      .filter((line) => line.startsWith("  ") && line.includes(".test.mjs > "))
      .map((line) => line.trim())
      .sort();
    expect(lines).toEqual([
      "aliases.test.mjs > a skipped suite from importActual: a skipped suite (skip, skipIf, a skip option or .only elsewhere)",
      "aliases.test.mjs > a todo through the global object: a todo test",
      "aliases.test.mjs > an expected failure from importActual: marked to fail (fails), so its failure passes",
      "plain.test.mjs > a fails option: marked to fail (fails), so its failure passes",
      "plain.test.mjs > a skip option: a skipped test (skip, skipIf, a skip option or .only elsewhere)",
      "plain.test.mjs > a skipIf: a skipped test (skip, skipIf, a skip option or .only elsewhere)",
      "plain.test.mjs > a skipped suite: a skipped suite (skip, skipIf, a skip option or .only elsewhere)",
      "plain.test.mjs > a skipped test: a skipped test (skip, skipIf, a skip option or .only elsewhere)",
      "plain.test.mjs > a todo: a todo test",
      "plain.test.mjs > an expected failure: marked to fail (fails), so its failure passes",
      "plain.test.mjs > skips itself: skipped itself at run time; list it in runtimeSkips with the reason",
    ]);
  });

  it("fails a test marked to fail while it runs and a test kept from running", async () => {
    const run = await vitestRun({
      "records.test.mjs": `
it("marks itself to fail", (context) => {
  context.task.fails = true;
  expect(1).toBe(2);
});
it("keeps the next test from running", (context) => {
  for (const task of context.task.file.tasks)
    if (task.name === "never runs") task.mode = "skip";
});
it("never runs", () => { expect(1).toBe(2); });
`,
    });
    expect(run.failed).toBe(true);
    expect(run.output).toMatch(
      /marks itself to fail[^\n]*\n[^\n]*A test marked to fail passes when it fails/,
    );
    expect(run.output).toContain(
      "records.test.mjs > never runs: never ran, although collected to run",
    );
  });

  it("passes a listed run-time skip and fails a listed name no test has", async () => {
    const files = {
      "listed.test.mjs": `${PASSING}
it("needs a desktop", (context) => { context.skip(!process.env.PROBE_DESKTOP, "no desktop"); });
`,
    };
    const listed = { "listed.test.mjs > needs a desktop": "CI has none." };
    expect(await vitestRun(files, listed)).toMatchObject({ failed: false });
    const stale = await vitestRun(files, {
      ...listed,
      "listed.test.mjs > renamed": "CI has none.",
    });
    expect(stale.failed).toBe(true);
    expect(stale.output).toContain(
      "listed.test.mjs > renamed: listed in runtimeSkips, but no such test",
    );
  });

  it("checks only todo and fails tests when a name filter skips the rest", async () => {
    const files = {
      "filtered.test.mjs": `${PASSING}
it.skip("a skipped test", () => { expect(1).toBe(2); });
`,
    };
    expect(await vitestRun(files, {}, "passes")).toMatchObject({
      failed: false,
    });
    const todo = await vitestRun(
      { ...files, "todo.test.mjs": `it.todo("passes later");\n` },
      {},
      "passes",
    );
    expect(todo.failed).toBe(true);
    expect(todo.output).toContain("todo.test.mjs > passes later: a todo test");
    expect(todo.output).not.toContain("a skipped test");
  });

  it("leaves a run of tests that all run alone", async () => {
    const run = await vitestRun({ "plain.test.mjs": PASSING });
    expect(run.failed).toBe(false);
    expect(run.output).not.toContain("Every test must run");
  });
});

const JEST = createRequire(import.meta.url).resolve("jest/bin/jest");

/** Runs Jest with the guard as test/setup.cjs and jest.config.cjs wire it. */
async function jestRun(
  files: Readonly<Record<string, string>>,
  ...options: string[]
): Promise<RunResult> {
  const root = await project({
    ...files,
    "setup.cjs": `require(${JSON.stringify(JEST_GUARD)}).forbidExpectedFailures(globalThis);\n`,
  });
  roots.push(root);
  const config = {
    rootDir: root,
    testMatch: ["<rootDir>/*.test.cjs"],
    testEnvironment: "node",
    transform: {},
    setupFilesAfterEnv: ["<rootDir>/setup.cjs"],
    reporters: ["default", JEST_GUARD],
    cache: false,
    watchman: false,
  };
  const args = [JEST, "--config", JSON.stringify(config), ...options];
  return new Promise((resolve) => {
    execFile(
      process.execPath,
      args,
      { cwd: root, env: { ...process.env, CI: "true" } },
      (error, stdout, stderr) => {
        resolve({ failed: error !== null, output: `${stdout}${stderr}` });
      },
    );
  });
}

const JEST_PASSING = `test("passes", () => { expect(1).toBe(1); });\n`;
const EXPECTED_FAILURE = "A `failing` test passes when it fails";

describe("Jest (test/setup.notRun.cjs in both projects)", () => {
  it("is the reporter of the run and set up before every test file", async () => {
    const require = createRequire(import.meta.url);
    const config = require(join(MOBILE, "jest.config.cjs")) as {
      reporters: string[];
      projects: { setupFilesAfterEnv: string[] }[];
    };
    expect(config.reporters).toContain("<rootDir>/test/setup.notRun.cjs");
    const setups = await Promise.all(
      config.projects.map(({ setupFilesAfterEnv }) =>
        readFile(
          setupFilesAfterEnv.join().replace("<rootDir>", MOBILE),
          "utf8",
        ),
      ),
    );
    expect(setups).toHaveLength(2);
    const common = await readFile(join(MOBILE, "test/setup.cjs"), "utf8");
    expect(common).toContain(
      'require("./setup.notRun.cjs").forbidExpectedFailures(globalThis);',
    );
    for (const setup of setups)
      expect(
        setup === common || setup.includes('require("./setup.cjs");'),
      ).toBe(true);
  });

  it("fails on every test that does not run, also through another object", async () => {
    const run = await jestRun({
      "aliases.test.cjs": `${JEST_PASSING}
const scope = globalThis;
scope.test.failing("an expected failure through the global object", () => { expect(1).toBe(2); });
`,
      "each.test.cjs": `${JEST_PASSING}
const { it } = require("@jest/globals");
it.only.failing.each([1])("an expected failure %s", () => { expect(1).toBe(2); });
`,
      "concurrent.test.cjs": `${JEST_PASSING}
test.concurrent.only.failing("an expected failure", async () => { expect(1).toBe(2); });
`,
      "globals.test.cjs": `${JEST_PASSING}
const { xit, test: probe } = require("@jest/globals");
xit("a skipped test from @jest/globals", () => { expect(1).toBe(2); });
probe.todo("a todo");
describe.skip("a skipped suite", () => {
  probe("inside", () => { expect(1).toBe(2); });
});
`,
    });
    expect(run.failed).toBe(true);
    for (const file of ["aliases", "each", "concurrent"].map(
      (name) => `${name}.test.cjs`,
    ))
      expect(run.output).toMatch(
        new RegExp(`FAIL \\./${file}\\n[^\\n]*\\n\\n *${EXPECTED_FAILURE}`),
      );
    const lines = run.output
      .split("\n")
      .filter((line) => line.startsWith("  globals.test.cjs > "))
      .map((line) => line.trim())
      .sort();
    expect(lines).toEqual([
      "globals.test.cjs > a skipped suite inside: pending (skip, x*, describe.skip or .only elsewhere)",
      "globals.test.cjs > a skipped test from @jest/globals: pending (skip, x*, describe.skip or .only elsewhere)",
      "globals.test.cjs > a todo: todo",
    ]);
  });

  it("checks only the selected tests when a name filter skips the rest", async () => {
    const files = {
      "filtered.test.cjs": `${JEST_PASSING}
test.skip("a skipped test", () => { expect(1).toBe(2); });
`,
    };
    expect(await jestRun(files, "--testNamePattern", "passes")).toMatchObject({
      failed: false,
    });
    expect((await jestRun(files)).failed).toBe(true);
  });

  it("leaves a run of tests that all run alone", async () => {
    const run = await jestRun({ "plain.test.cjs": JEST_PASSING });
    expect(run.failed).toBe(false);
    expect(run.output).not.toContain("Every test must run");
  });
});
