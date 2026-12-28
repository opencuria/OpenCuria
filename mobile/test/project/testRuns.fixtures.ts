/**
 * Real Vitest and Jest runs over throwaway test files, for the tests of the
 * runners' shared setup (the not-run reporters, the console guards).
 */
import { execFile } from "node:child_process";
import { mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Writable } from "node:stream";
import { fileURLToPath } from "node:url";
import { stripVTControlCharacters } from "node:util";
import { createVitest } from "vitest/node";
import { sharedTest } from "../../../vitest.shared";

export const REPOSITORY = fileURLToPath(new URL("../../../", import.meta.url));
export const MOBILE = join(REPOSITORY, "mobile");
const JEST_GUARD = join(MOBILE, "test/setup.notRun.cjs");

const roots: string[] = [];

/** Writes `files` to a new directory that resolves the repository's packages. */
async function project(files: Readonly<Record<string, string>>) {
  const root = await mkdtemp(join(tmpdir(), "opencuria-test-runs-"));
  roots.push(root);
  await symlink(join(REPOSITORY, "node_modules"), join(root, "node_modules"));
  for (const [name, text] of Object.entries(files))
    await writeFile(join(root, name), text);
  return root;
}

/** Removes the directories of the runs so far (each test file's afterEach). */
export async function removeProjects(): Promise<void> {
  await Promise.all(
    roots.splice(0).map((root) => rm(root, { recursive: true, force: true })),
  );
}

/** A stream that keeps what is written to it. */
function sink(): { stream: Writable; text: () => string } {
  const chunks: string[] = [];
  const stream = new Writable({
    write(chunk: Buffer, _encoding, done) {
      chunks.push(chunk.toString());
      done();
    },
  });
  // Vitest pipes each worker into the shared reporter output. A worker
  // finishing must leave it open for the final summary and the other workers.
  stream.end = () => stream;
  return { stream, text: () => chunks.join("") };
}

interface RunResult {
  failed: boolean;
  output: string;
}

/** Runs Vitest with the shared settings over `files` (`*.test.mjs`). */
export async function vitestRun(
  files: Readonly<Record<string, string>>,
  runtimeSkips: Readonly<Record<string, string>> = {},
  testNamePattern?: string,
): Promise<RunResult> {
  const root = await project(files);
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
    out.stream.destroy();
  }
  const failed = process.exitCode === 1;
  process.exitCode = exitCode;
  return { failed, output: stripVTControlCharacters(out.text()) };
}

const JEST = createRequire(import.meta.url).resolve("jest/bin/jest");

/** Requires the not-run guard as test/setup.cjs does. */
const NOT_RUN_SETUP = `const NotRun = require(${JSON.stringify(JEST_GUARD)});
NotRun.forbidExpectedFailures(globalThis);
NotRun.lockExpectedFailures(globalThis);
`;

/**
 * Runs Jest over `files` (`*.test.cjs`) with `setup` as its setup file and
 * the not-run guard as reporter, as jest.config.cjs wires them.
 */
export async function jestRun(
  files: Readonly<Record<string, string>>,
  options: readonly string[] = [],
  setup: string = NOT_RUN_SETUP,
): Promise<RunResult> {
  const root = await project({ ...files, "setup.cjs": setup });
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
  return runJest(root, config, options);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** The iOS project of jest.config.cjs (jest-expo, test/setup.cjs). */
function iosProject(): Record<string, unknown> {
  const config: unknown = createRequire(import.meta.url)(
    join(MOBILE, "jest.config.cjs"),
  );
  const projects: unknown[] =
    isRecord(config) && Array.isArray(config["projects"])
      ? config["projects"]
      : [];
  const ios = projects.find(
    (project) => isRecord(project) && project["displayName"] === "ios",
  );
  if (!isRecord(ios)) throw new Error("jest.config.cjs has no ios project");
  return ios;
}

/**
 * Runs Jest with the settings of the app's iOS project (jest-expo, the full
 * test/setup.cjs) over `files` (`*.test.tsx`, rendering React Native).
 */
export async function expoJestRun(
  files: Readonly<Record<string, string>>,
): Promise<RunResult> {
  const root = await project(files);
  const config = {
    ...iosProject(),
    rootDir: MOBILE,
    roots: [root],
    testMatch: [join(root, "*.test.tsx")],
    testPathIgnorePatterns: ["/node_modules/"],
    reporters: ["default", JEST_GUARD],
    randomize: true,
    cache: false,
    watchman: false,
  };
  return runJest(root, config, []);
}

function runJest(
  root: string,
  config: Readonly<Record<string, unknown>>,
  options: readonly string[],
): Promise<RunResult> {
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
