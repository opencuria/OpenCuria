/**
 * Test settings every Vitest run of the workspaces shares:
 *
 * - random order of files and tests; the run prints its seed and
 *   `--sequence.seed=<seed>` repeats that order;
 * - vitest.setup.ts fails a test that writes to console.error/warn;
 * - V8 coverage (`--coverage`, `npm run test:coverage`) of the measured
 *   sources into `coverage/coverage-summary.json`, which
 *   `scripts/repo_rules/coverage_floors_ts.py` holds to its floors.
 */
import { fileURLToPath } from "node:url";
import { coverageConfigDefaults, type ViteUserConfig } from "vitest/config";

const FAIL_ON_CONSOLE = fileURLToPath(
  new URL("./vitest.setup.ts", import.meta.url),
);

/** Test helpers next to the sources and generated code: never measured. */
const NOT_MEASURED = [
  "**/generated/**",
  "**/*.fixtures.{ts,tsx}",
  "**/testUtils.*",
  "**/test-mocks/**",
  "**/test-vite.config.ts",
];

interface SharedTestOptions {
  /** Source globs whose coverage counts (relative to the Vitest root). */
  measured: string[];
  /**
   * Measured sources the tests run only in child processes, which the test
   * process's V8 coverage cannot see; each with the reason.
   */
  unmeasured?: Readonly<Record<string, string>>;
  /**
   * Count every measured file (the default) or only the files the tests
   * load: a workspace whose sources two runners test measures per runner,
   * and `npm run check:coverage` asks them to load every module with logic
   * between them.
   */
  allMeasured?: boolean;
  /** Where the coverage reports go (relative to the Vitest root). */
  reports?: string;
  /** The workspace's own setup files, after the console guard. */
  setupFiles?: string[];
}

/** The shared `test` settings, completed by each workspace's own. */
export function sharedTest(options: SharedTestOptions) {
  return {
    sequence: { shuffle: true },
    setupFiles: [FAIL_ON_CONSOLE, ...(options.setupFiles ?? [])],
    coverage: {
      provider: "v8" as const,
      // Statements, branches and functions from the source's syntax tree
      // (V8's ranges only give the counts): V8's own ranges vary with how
      // often code ran, so branch totals moved with the test order.
      experimentalAstAwareRemapping: true,
      all: options.allMeasured ?? true,
      include: options.measured,
      exclude: [
        ...coverageConfigDefaults.exclude,
        ...NOT_MEASURED,
        ...Object.keys(options.unmeasured ?? {}),
      ],
      reporter: ["text-summary", "json-summary"],
      reportsDirectory: options.reports ?? "coverage",
    },
  };
}

interface PackageTestOptions {
  /** The test files, relative to the package. */
  include: string[];
  /** Tests that start processes run one process per file. */
  pool?: "forks";
  testTimeout?: number;
  /** Sources only child processes of the tests run, with the reason. */
  unmeasured?: Readonly<Record<string, string>>;
}

/**
 * The config of a Node package in packages/: sources in `src/`, tests in
 * `test/`; `configUrl` is the config's `import.meta.url`.
 */
export function packageConfig(
  configUrl: string,
  { unmeasured = {}, ...options }: PackageTestOptions,
): ViteUserConfig {
  return {
    root: fileURLToPath(new URL(".", configUrl)),
    test: {
      ...sharedTest({ measured: ["src/**"], unmeasured }),
      environment: "node",
      ...options,
    },
  };
}
