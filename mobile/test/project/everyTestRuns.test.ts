import { execFile } from "node:child_process";
import {
  mkdtemp,
  readdir,
  readFile,
  rm,
  symlink,
  writeFile,
} from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Writable } from "node:stream";
import { fileURLToPath } from "node:url";
import { stripVTControlCharacters } from "node:util";
import { Linter } from "eslint";
import { afterEach, describe, expect, it } from "vitest";
import { createVitest, resolveConfig } from "vitest/node";
import { restrictedSyntax, testRules } from "../../../eslint.shared";
import { sharedTest } from "../../../vitest.shared";

/**
 * Both runners of mobile fail a run in which a test does not run as a test:
 * skipped, todo or passing by failing (Vitest's `fails`, Jest's `failing`),
 * whatever syntax made it so. vitest.notRun.ts (every Vitest config, through
 * vitest.shared.ts) and test/setup.notRun.cjs (both Jest projects) read what
 * the runner collected, so the forms ESLint cannot see (an alias of the test
 * API, the global object, a run-time import) fail too. Each case runs the
 * real runner over throwaway test files. A test the runner never got (one
 * registered on a condition, a row a table drops where it runs) is ESLint's
 * (eslint.shared.ts testRules, eslint.collection.ts), an empty table of
 * cases the setups' (Jest's own).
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
  return { failed, output: stripVTControlCharacters(out.text()) };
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

  it("fails a test marked to fail while the file runs and a test kept from running", async () => {
    const run = await vitestRun({
      "records.test.mjs": `
describe("in order", { shuffle: false }, () => {
  it("marks itself to fail", (context) => {
    context.task.fails = true;
    expect(1).toBe(2);
  });
  it("marks itself to fail once it failed", (context) => {
    context.onTestFailed(() => { Object.assign(context.task, { fails: true }); });
    expect(1).toBe(2);
  });
  it("redefines its mark", (context) => {
    Object.defineProperty(context.task, "fails", { value: true });
    expect(1).toBe(2);
  });
  it("marks a later test to fail", (context) => {
    for (const task of context.task.suite.tasks)
      if (task.name === "is marked by another") task.fails = true;
  });
  it("is marked by another", () => { expect(1).toBe(2); });
  it("keeps the next test from running", (context) => {
    for (const task of context.task.suite.tasks)
      if (task.name === "never runs") task.mode = "skip";
  });
  it("never runs", () => { expect(1).toBe(2); });
});
`,
    });
    expect(run.failed).toBe(true);
    expect(run.output).toContain("Tests  5 failed | 1 passed (7)");
    expect(run.output).toContain(
      "records.test.mjs > in order > never runs: never ran, although collected to run",
    );
    expect(run.output).toMatch(
      /FAIL {2}records\.test\.mjs > in order > marks itself to fail once it failed\n(?:.*\n)*?Error: A test marked to fail passes when it fails/,
    );
    for (const name of ["marks itself to fail", "marks a later test to fail"])
      expect(run.output).toContain(
        `FAIL  records.test.mjs > in order > ${name}\nError: A test marked to fail passes when it fails`,
      );
    expect(run.output).toContain(
      "FAIL  records.test.mjs > in order > redefines its mark\nTypeError: Cannot redefine property: fails",
    );
  });

  it("fails a test given any truthy fails mark while its file is collected", async () => {
    const run = await vitestRun({
      "collected.test.mjs": `import { getCurrentSuite } from "vitest/suite";
${PASSING}
it("is marked while collected", () => { expect(1).toBe(2); });
Object.assign(getCurrentSuite().tasks.at(-1), { fails: 1 });
`,
    });
    expect(run.failed).toBe(true);
    expect(run.output).toContain(
      "collected.test.mjs > is marked while collected: marked to fail (fails), so its failure passes",
    );
  });

  it("fails a test or suite table that registers no test", async () => {
    const run = await vitestRun({
      "rows.test.mjs": `${PASSING}
it.each([1, 2])("case %s", (row) => { expect(row).toBeGreaterThan(0); });
describe.for([1])("suite %s", (row) => {
  it.concurrent.for([[row]])("case %s", ([value]) => { expect(value).toBe(1); });
});
`,
      "each.test.mjs": `${PASSING}\nit.each([])("case %s", () => { expect(1).toBe(2); });\n`,
      "for.test.mjs": `${PASSING}\nit.concurrent.for([])("case %s", () => { expect(1).toBe(2); });\n`,
      "suites.test.mjs": `${PASSING}\ndescribe.each([])("suite %s", () => { it("inside", () => { expect(1).toBe(2); }); });\n`,
    });
    expect(run.failed).toBe(true);
    for (const table of ["it.each", "it.for", "describe.each"])
      expect(run.output).toContain(`${table}(...) got an empty table`);
    expect(run.output).toContain("Test Files  3 failed | 1 passed (4)");
    expect(run.output).toContain("Tests  4 passed (4)");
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

  it("fails a test whose task is replaced while the file runs", async () => {
    const run = await vitestRun({
      "swapped.test.mjs": `${PASSING}
it("is swapped", () => { expect(1).toBe(2); });
beforeAll((file) => {
  const index = file.tasks.findIndex((task) => task.name === "is swapped");
  file.tasks[index] = { ...file.tasks[index], fails: true };
});
`,
      "quiet.test.mjs": `${PASSING}
it("is swapped quietly", () => { expect(1).toBe(2); });
beforeAll((file) => {
  const index = file.tasks.findIndex((task) => task.name === "is swapped quietly");
  Reflect.set(file.tasks, index, { ...file.tasks[index], fails: true });
});
`,
      "reassigned.test.mjs": `describe("a suite", () => {
  it("is swapped", () => { expect(1).toBe(2); });
  beforeAll((suite) => {
    suite.tasks = suite.tasks.map((task) => ({ ...task, fails: true }));
  });
});
`,
    });
    expect(run.failed).toBe(true);
    expect(run.output).toContain("Tests  1 failed | 1 passed | 3 skipped (5)");
    const readOnly = "TypeError: Cannot assign to read only property";
    for (const failure of [
      `swapped.test.mjs [ swapped.test.mjs ]\n${readOnly} '1' of object '[object Array]'`,
      `reassigned.test.mjs > a suite\n${readOnly} 'tasks' of object '#<Object>'`,
      "quiet.test.mjs > is swapped quietly\nAssertionError: expected 1 to be 2",
    ])
      expect(run.output).toContain(`FAIL  ${failure}`);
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
    "setup.cjs": `const NotRun = require(${JSON.stringify(JEST_GUARD)});
NotRun.forbidExpectedFailures(globalThis);
NotRun.lockExpectedFailures(globalThis);
`,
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
const JEST_STATE = `const state = Object.getOwnPropertySymbols(globalThis).find(
  (symbol) => symbol.description === "JEST_STATE_SYMBOL",
);
`;
const EXPECTED_FAILURE = "A `failing` test passes when it fails";
const REPLACED = "The tests of a file run as collected";

describe("Jest (test/setup.notRun.cjs in both projects)", () => {
  it("is the reporter of the run and set up before every test file", async () => {
    const require = createRequire(import.meta.url);
    const config = require(join(MOBILE, "jest.config.cjs")) as {
      randomize: boolean;
      reporters: string[];
      projects: { setupFilesAfterEnv: string[] }[];
    };
    expect(config.reporters).toContain("<rootDir>/test/setup.notRun.cjs");
    // Random order is a global setting of Jest (no project can change it).
    expect(config.randomize).toBe(true);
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
      'const NotRun = require("./setup.notRun.cjs");\nNotRun.forbidExpectedFailures(globalThis);\nNotRun.lockExpectedFailures(globalThis);',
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

  it("fails a test whose record is marked failing while the file is collected or runs", async () => {
    const state = JEST_STATE;
    const run = await jestRun({
      "record.test.cjs": `${JEST_PASSING}${state}
test("marks its record failing", () => {
  globalThis[state].currentlyRunningTest.failing = true;
  expect(1).toBe(2);
});
`,
      "collected.test.cjs": `${JEST_PASSING}${state}
test("is marked while collected", () => { expect(1).toBe(2); });
const { children } = globalThis[state].currentDescribeBlock;
children[children.length - 1].failing = true;
`,
    });
    expect(run.failed).toBe(true);
    for (const name of [
      "marks its record failing",
      "is marked while collected",
    ])
      expect(run.output).toMatch(
        new RegExp(`● ${name}\\n\\n *${EXPECTED_FAILURE}`),
      );
  });

  it("fails a test whose record is replaced or dropped while the file runs", async () => {
    const run = await jestRun({
      "swapped.test.cjs": `${JEST_PASSING}${JEST_STATE}
test("is swapped", () => { expect(1).toBe(2); });
beforeAll(() => {
  const { children } = globalThis[state].rootDescribeBlock;
  const index = children.findIndex((child) => child.name === "is swapped");
  Reflect.set(children, index, { ...children[index], failing: true });
});
`,
      "nested.test.cjs": `${JEST_STATE}
describe("a suite", () => {
  test("is swapped", () => { expect(1).toBe(2); });
  beforeAll(() => {
    const [suite] = globalThis[state].rootDescribeBlock.children;
    suite.children = suite.children.map((child) => ({ ...child, failing: true }));
  });
});
`,
      "dropped.test.cjs": `${JEST_PASSING}${JEST_STATE}
test("is dropped", () => { expect(1).toBe(2); });
beforeAll(() => {
  const { children } = globalThis[state].rootDescribeBlock;
  const index = children.findIndex((child) => child.name === "is dropped");
  children[index] = children[1 - index];
});
`,
    });
    expect(run.failed).toBe(true);
    for (const name of ["passes", "is swapped", "a suite › is swapped"])
      expect(run.output).toMatch(new RegExp(`● ${name}\\n\\n *${REPLACED}`));
    expect(run.output).toMatch(
      /● Test suite failed to run\n\n *Every collected test runs \(test\/setup\.notRun\.cjs\); these never ran:\n *is dropped\n/,
    );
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

describe("Vitest configs (vitest.shared.ts)", () => {
  it("each shuffles, runs the console guard first and the not-run reporter", async () => {
    const workspaces = [
      "webapp",
      "mobile",
      ...(await readdir(join(REPOSITORY, "packages"), { withFileTypes: true }))
        .filter((entry) => entry.isDirectory())
        .map(({ name }) => `packages/${name}`),
    ];
    const configs: string[] = [];
    for (const workspace of workspaces) {
      const config = join(REPOSITORY, workspace, "vitest.config.ts");
      const names = await readdir(join(REPOSITORY, workspace));
      if (!names.includes("vitest.config.ts")) continue;
      configs.push(workspace);
      const { vitestConfig } = await resolveConfig({ config, watch: false });
      expect(vitestConfig.sequence.shuffle).toBe(true);
      expect(vitestConfig.sequence.sequencer.name).toBe("RandomSequencer");
      expect(vitestConfig.setupFiles[0]).toBe(
        join(REPOSITORY, "vitest.setup.ts"),
      );
      expect(
        vitestConfig.reporters.map((reporter) =>
          Array.isArray(reporter) ? reporter[0] : reporter.constructor.name,
        ),
      ).toContain("NotRunReporter");
    }
    expect(configs).toEqual([
      "webapp",
      "mobile",
      "packages/chat-core",
      "packages/client",
      "packages/computer-use",
    ]);
  });
});

const REGISTERED =
  "Register each test and suite by a statement of its module or its suite's body";
const SUITE_BODY = "A suite body declares and registers only";
const SHUFFLE = "Tests run in random order";

/** What ESLint's shared test rules report in a test file, by line. */
function registrationProblems(code: string): string[] {
  const linter = new Linter({ configType: "flat" });
  const config = [{ rules: restrictedSyntax({ tests: true }) }];
  return linter
    .verify(code, config, "probe.test.mjs")
    .map(({ line, message }) => {
      const ban = message.startsWith(REGISTERED)
        ? "registered on a condition"
        : message.startsWith(SUITE_BODY)
          ? "control flow in a suite body"
          : message.startsWith(SHUFFLE)
            ? "out of random order"
            : message;
      return `${String(line)}: ${ban}`;
    });
}

describe("ESLint (eslint.shared.ts testRules): every test is registered", () => {
  it("passes tests and suites registered by statements of the module or a suite body", () => {
    expect(
      registrationProblems(`
describe("a suite", () => {
  const rows = [1];
  function double(value) { return value * 2; }
  beforeEach(() => {});
  it("a test", () => { if (double(1) === 2) expect(1).toBe(1); });
  it.each(rows)("case %s", (row) => { expect(row).toBe(1); });
  describe.for(rows)("suite %s", (row) => {
    it.concurrent("inside", () => { expect(row).toBe(1); });
  });
});
it("a module test", () => { expect(1).toBe(1); });
`),
    ).toEqual([]);
  });

  it("fails a test registered on a condition, in a loop or in a helper", () => {
    expect(
      registrationProblems(`
if (process.env.TOOL !== undefined) {
  it("needs a tool", () => { expect(1).toBe(2); });
}
process.env.TOOL && it("needs a tool too", () => { expect(1).toBe(2); });
for (const tool of TOOLS) describe(tool, () => {});
TOOLS.forEach((tool) => { it(tool, () => {}); });
function register() { it("in a helper", () => {}); }
beforeAll(() => { it("in a hook", () => {}); });
`),
    ).toEqual(
      [3, 5, 6, 7, 8, 9].map(
        (line) => `${String(line)}: registered on a condition`,
      ),
    );
  });

  it("fails a suite body with control flow", () => {
    expect(
      registrationProblems(`
describe("needs a tool", () => {
  if (process.env.TOOL === undefined) return;
  it("uses it", () => { expect(1).toBe(2); });
});
describe("branches", () => {
  try {
    it("in a try", () => {});
  } catch {}
});
`),
    ).toEqual([
      "3: control flow in a suite body",
      "7: control flow in a suite body",
      "8: registered on a condition",
    ]);
  });

  it("fails a suite or test that opts out of random order", () => {
    expect(
      registrationProblems(`
describe("in order", { shuffle: false }, () => {
  it("first", { shuffle: false }, () => { expect(1).toBe(1); });
});
`),
    ).toEqual(["2: out of random order", "3: out of random order"]);
  });
});

const ENVIRONMENT = "opencuria/collection-reads-no-environment";

/** The lines where test files' rules (testRules) report reading the environment. */
function environmentReads(code: string): number[] {
  const linter = new Linter({ configType: "flat" });
  const messages = linter.verify(code, [testRules], "probe.test.mjs");
  // A snippet that does not parse would report nothing.
  expect(messages.filter(({ fatal }) => fatal)).toEqual([]);
  return messages
    .filter(({ ruleId }) => ruleId === ENVIRONMENT)
    .map(({ line }) => line);
}

const ENVIRONMENT_IMPORTS = `import { existsSync, readdirSync, readFileSync } from "node:fs";
import { platform } from "node:os";
import { Platform } from "react-native";
`;

describe("ESLint (eslint.collection.ts): collection reads no environment", () => {
  it("fails tables and registrations that depend on where the file runs", () => {
    expect(
      environmentReads(`${ENVIRONMENT_IMPORTS}
const ROWS = ["base", "tool"].filter((row) => row === "base" || process.env.TOOL !== undefined);
it.each(ROWS)("drives %s", (row) => { expect(row).toBe("base"); });
describe.each(Platform.OS === "ios" ? ["ios"] : ["ios", "android"])("on %s", () => {
  it("renders", () => { expect(1).toBe(1); });
});
function tools() { return existsSync("/usr/bin/tool") ? ["tool"] : []; }
it.each(tools())("finds %s", () => { expect(1).toBe(1); });
const rows = { get all() { return platform() === "linux" ? [1] : [1, 2]; } };
it.each(rows.all)("row %s", () => { expect(1).toBe(1); });
describe("a suite", () => {
  const tool = import.meta.env.TOOL;
  it("uses it", () => { expect(tool).toBe(1); });
});
const native = (await vi.importActual("react-native")).Platform.OS;
const fonts = readdirSync("/usr/share/fonts");
const agent = globalThis.navigator.userAgent;
const system = require("node:child_process").execFileSync("uname");
`),
    ).toEqual([5, 7, 10, 12, 15, 18, 19, 20, 21]);
  });

  it("follows the sources through other names, the global object and built paths", () => {
    expect(
      environmentReads(`import fs, { promises, readdirSync } from "node:fs";
import { join } from "node:path";
import * as ReactNative from "react-native";
const { userAgent } = navigator;
const browser = navigator;
const mac = browser.userAgent.includes("Mac");
const { platform } = globalThis.navigator;
const scope = { agent: navigator };
const pad = isPad(navigator);
const desktop = document.defaultView.navigator.platform;
const env = Reflect.get(globalThis, "process").env;
const SYSTEM = "/etc";
const certificates = readdirSync(SYSTEM);
const fonts = readdirSync(join("/usr/share", "fonts"));
const tools = readdirSync(\`/opt/\${env.TOOL}\`);
const home = readdirSync(new URL("file:///home"));
const { existsSync } = fs;
const hasTool = existsSync("tool");
const { access } = promises;
const probed = access("tool");
const { Platform } = ReactNative;
const ios = Platform.OS === "ios";
function filesIn(directory) { return readdirSync(directory); }
const keys = filesIn("/etc/ssl");
function probe(files) { return files.existsSync("tool"); }
const probedTool = probe(fs);
`),
    ).toEqual([4, 6, 7, 8, 9, 10, 11, 13, 14, 15, 16, 18, 20, 22, 23, 25]);
  });

  it("leaves what tests and hooks read and the repository's files", () => {
    expect(
      environmentReads(`${ENVIRONMENT_IMPORTS}
const SOURCE = readFileSync(new URL("./module.ts", import.meta.url), "utf8");
process.env.TZ = "UTC";
function hasDesktop() { return process.env.DESKTOP !== undefined; }
function cleanUp() { delete process.env.PROBE; return platform(); }
beforeAll(() => { expect(Platform.OS).toBe("ios"); });
afterEach(cleanUp);
it("needs a desktop", (context) => {
  context.skip(!hasDesktop() || !existsSync("/usr/bin/xdotool"), "no desktop");
  expect(platform()).toBe(SOURCE);
});
export function exported() { return process.platform; }
const clipboard = navigator.clipboard;
const { clipboard: shared } = navigator;
const descriptor = Object.getOwnPropertyDescriptor(navigator, "clipboard");
Object.defineProperty(navigator, "clipboard", { value: shared });
vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mac");
const browser = navigator;
it("reads where it runs", () => { expect(browser.userAgent).toBe(descriptor); });
const fixtures = readdirSync(new URL("./fixtures", import.meta.url));
`),
    ).toEqual([]);
  });
});
