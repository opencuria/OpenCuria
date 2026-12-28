/**
 * Test settings every Vitest run of the workspaces shares:
 *
 * - random order of files and tests; the run prints its seed and
 *   `--sequence.seed=<seed>` repeats that order;
 * - vitest.setup.ts fails a test that writes to console.error/warn;
 * - vitest.notRun.ts fails the run when a test is skipped, todo or marked
 *   to fail (`fails`);
 * - V8 coverage (`--coverage`, `npm run test:coverage`) of the measured
 *   sources into `coverage/coverage-summary.json`, which
 *   `scripts/repo_rules/coverage_floors_ts.py` holds to its floors.
 */
import { relative } from "node:path";
import { fileURLToPath } from "node:url";
import { coverageConfigDefaults, type ViteUserConfig } from "vitest/config";
import { generatedIn } from "./generated";
import { NotRunReporter, type RuntimeSkips } from "./vitest.notRun";

const FAIL_ON_CONSOLE = fileURLToPath(
  new URL("./vitest.setup.ts", import.meta.url),
);

/**
 * Vitest's own reporters when a config names none (`default`, and on GitHub
 * Actions its annotations), which naming the not-run reporter replaces.
 */
const VITEST_REPORTERS =
  process.env["GITHUB_ACTIONS"] === "true"
    ? ["default", "github-actions"]
    : ["default"];

/** Test helpers next to the sources: never measured (generated code neither). */
const NOT_MEASURED = [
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
  /** Generated sources (relative to the Vitest root): never measured. */
  generated?: string[];
  /** Where the coverage reports go (relative to the Vitest root). */
  reports?: string;
  /** The workspace's own setup files, after the console guard. */
  setupFiles?: string[];
  /**
   * Tests that skip themselves at run time (`context.skip(condition, note)`)
   * where CI lacks what they need, by `<module> > <full name>`, each with
   * the reason; any other skipped, todo or `fails` test fails the run.
   */
  runtimeSkips?: RuntimeSkips;
}

/** The shared `test` settings, completed by each workspace's own. */
export function sharedTest(options: SharedTestOptions) {
  return {
    sequence: { shuffle: true },
    setupFiles: [FAIL_ON_CONSOLE, ...(options.setupFiles ?? [])],
    reporters: [...VITEST_REPORTERS, new NotRunReporter(options.runtimeSkips)],
    coverage: {
      provider: "v8" as const,
      // Vitest 4 measures every matching file if include is set. Mobile's
      // logic and UI suites check their combined coverage of the sources.
      ...(options.allMeasured === false
        ? {}
        : {
            include: options.measured.map((glob) =>
              glob.endsWith("/**")
                ? glob + "/*.{js,jsx,ts,tsx,mjs,cjs,mts,cts,vue}"
                : glob,
            ),
          }),
      exclude: [
        ...coverageConfigDefaults.exclude,
        "**/*.d.ts",
        "**/*.{test,spec}.{ts,tsx,js,mjs}",
        "test/**",
        ...NOT_MEASURED,
        ...(options.generated ?? []),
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
  /** Tests that skip themselves where CI lacks what they need (sharedTest). */
  runtimeSkips?: RuntimeSkips;
}

/**
 * The config of a Node package in packages/: sources in `src/`, tests in
 * `test/`; `configUrl` is the config's `import.meta.url`.
 */
export function packageConfig(
  configUrl: string,
  { unmeasured = {}, runtimeSkips = {}, ...options }: PackageTestOptions,
): ViteUserConfig {
  const root = fileURLToPath(new URL(".", configUrl));
  const generated = generatedIn(relative(import.meta.dirname, root));
  return {
    root,
    test: {
      ...sharedTest({
        measured: ["src/**"],
        unmeasured,
        runtimeSkips,
        generated,
      }),
      environment: "node",
      ...options,
    },
  };
}
