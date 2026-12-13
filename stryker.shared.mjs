/**
 * Mutation testing (Stryker with its Vitest runner, `npm run test:mutation`)
 * of the security-relevant client modules: one config per Vitest config
 * (stryker.client.config.mjs, stryker.webapp.config.mjs,
 * stryker.mobile.config.mjs). Each run copies only the files its tests read
 * into a sandbox below `.stryker-tmp/`, links the installed node_modules,
 * mutates `mutate` and runs, for every mutant, those of the modules' own tests
 * (`tests`) that cover it: the tests next to a module must kill its mutants,
 * not tests that happen to load it. A score below `floor` (the measured score
 * rounded down) fails the run; raise the floor when tests improve it, never
 * lower it. `npm run check:mutation` then holds every mutated file to its
 * floor in scripts/repo_rules/mutation/<name>.json, without the mutants that
 * <workspace>/mutation-equivalents.json documents as equivalent
 * (scripts/repo_rules/mutation_floors_ts.py).
 */

/**
 * Ignore rules that keep only `paths` (repository-relative files or
 * directories) and their ancestors' listed entries in the sandbox.
 * @param {readonly string[]} paths
 * @returns {string[]}
 */
function onlyPaths(paths) {
  /** @type {Set<string>} */
  const ancestors = new Set();
  for (const path of paths) {
    const parts = path.split("/");
    for (let depth = 1; depth < parts.length; depth += 1)
      ancestors.add(parts.slice(0, depth).join("/"));
  }
  const byDepth = [...ancestors].sort(
    (left, right) =>
      left.split("/").length - right.split("/").length ||
      left.localeCompare(right),
  );
  return [
    "/*",
    ...byDepth.flatMap((dir) => [`!/${dir}`, `/${dir}/*`]),
    ...paths.map((path) => `!/${path}`),
  ];
}

/**
 * Files every Vitest run reads: the shared settings, the generated folders
 * coverage leaves out, the console guard and the not-run reporter
 * (scripts/repo_rules/stryker_sandbox.py follows their imports).
 */
const SHARED_FILES = [
  "generated.ts",
  "package.json",
  "tsconfig.strictest.json",
  "vitest.notRun.ts",
  "vitest.setup.ts",
  "vitest.shared.ts",
];

/**
 * @typedef {{
 *   name: string;
 *   vitestConfig: string;
 *   mutate: string[];
 *   tests: string[];
 *   sandbox: string[];
 *   exclude?: string[];
 *   floor: number;
 * }} MutationTarget
 */

/**
 * The Stryker options of one target.
 * @param {MutationTarget} target `name` names the reports, `vitestConfig`
 *   the Vitest config of the `tests`, `sandbox` the paths the tests read
 *   besides the shared Vitest files, `exclude` ignore rules within them.
 * @returns {Record<string, unknown>}
 */
export function strykerConfig(target) {
  return {
    testRunner: "vitest",
    vitest: { configFile: target.vitestConfig },
    mutate: target.mutate,
    testFiles: target.tests,
    coverageAnalysis: "perTest",
    concurrency: 2,
    ignorePatterns: [
      ...onlyPaths([...SHARED_FILES, ...target.sandbox]),
      ...(target.exclude ?? []),
    ],
    tempDirName: ".stryker-tmp",
    reporters: ["clear-text", "progress", "html", "json"],
    htmlReporter: { fileName: `reports/mutation/${target.name}.html` },
    jsonReporter: { fileName: `reports/mutation/${target.name}.json` },
    thresholds: { high: 100, low: target.floor, break: target.floor },
  };
}
