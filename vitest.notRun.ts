/**
 * Reporter of every Vitest run (vitest.shared.ts): a run fails when one of
 * its tests does not run as a test, whatever syntax made it so.
 *
 * Vitest reports a skipped or todo test, and a test marked to fail
 * (`fails`) that fails, without failing the run; so a test that never runs,
 * or whose failure counts as a pass, would hide a broken behaviour. The
 * reporter reads what Vitest collected and ran, not the source, so an alias
 * of the test API, a run-time import of `vitest` or the global object hide
 * nothing:
 *
 * - a test or suite collected as skipped (`skip`, `skipIf`, a `skip` option,
 *   `.only` elsewhere in the file) or todo fails the run;
 * - a test marked `fails` fails the run;
 * - a test that skips itself while it runs (`context.skip()`) fails the run
 *   unless the workspace lists it in `runtimeSkips` with the reason, for a
 *   test that needs what CI lacks (a desktop, a reference binary); an entry
 *   that names no test of a module the run collected fails too;
 * - a test collected to run that never ran fails the run.
 *
 * A mark set while the file runs (`context.task.fails = true`) would never
 * reach the reporter: vitest.setup.ts keeps every test to its collected
 * mark (setting one fails that test). A test never registered (on a
 * condition, over an empty table, in a row a table drops where it runs)
 * reaches no runner: ESLint's registration bans (eslint.shared.ts), its
 * rule that collection reads no environment (eslint.collection.ts) and
 * vitest.setup.ts's table guard fail those.
 *
 * A run filtered by test name (`-t`, Stryker's per-mutant runs) or line
 * skips the other tests on purpose, so then only collected skips go
 * unchecked; an interrupted run (bail, Ctrl-C) has failed already.
 */
import { relative } from "node:path";
import type {
  Reporter,
  TestCase,
  TestModule,
  TestRunEndReason,
  TestSpecification,
  TestSuite,
  Vitest,
} from "vitest/node";

/**
 * Tests that may skip themselves at run time: `<module> > <full name>` (the
 * module relative to the Vitest root) with the reason.
 */
export type RuntimeSkips = Readonly<Record<string, string>>;

type Child = TestCase | TestSuite;

/** What one module's check needs to know besides its tests. */
interface ModuleCheck {
  readonly file: string;
  /** Whether a name or line filter skipped tests on purpose. */
  readonly filtered: boolean;
  readonly runtimeSkips: RuntimeSkips;
}

function collectedProblem(child: Child, check: ModuleCheck): string | null {
  const id = `${check.file} > ${child.fullName}`;
  const { mode } = child.options;
  if (mode === "todo") return `${id}: a todo ${child.type}`;
  if (mode === "skip" && !check.filtered)
    return `${id}: a skipped ${child.type} (skip, skipIf, a skip option or .only elsewhere)`;
  return null;
}

function testProblems(testCase: TestCase, check: ModuleCheck): string[] {
  const id = `${check.file} > ${testCase.fullName}`;
  const problems: string[] = [];
  // The runner turns the failure of a test with any truthy mark into a pass.
  const fails: unknown = testCase.options.fails;
  if (fails)
    problems.push(`${id}: marked to fail (fails), so its failure passes`);
  const collected = collectedProblem(testCase, check);
  const { state } = testCase.result();
  if (collected !== null) problems.push(collected);
  else if (
    state === "pending" ||
    (state === "passed" && testCase.diagnostic() === undefined)
  )
    problems.push(`${id}: never ran, although collected to run`);
  else if (
    testCase.options.mode !== "skip" &&
    state === "skipped" &&
    !(id in check.runtimeSkips)
  )
    problems.push(
      `${id}: skipped itself at run time; list it in runtimeSkips with the reason`,
    );
  return problems;
}

/** The problems of a suite's children; a skipped or todo suite counts once. */
function childProblems(
  children: Iterable<Child>,
  check: ModuleCheck,
): string[] {
  return [...children].flatMap((child) => {
    if (child.type === "test") return testProblems(child, check);
    const collected = collectedProblem(child, check);
    if (collected !== null) return [collected];
    return childProblems(child.children, check);
  });
}

/** Ids of every test a module collected. */
function testIds(module: TestModule, file: string): string[] {
  return [...module.children.allTests()].map(
    (testCase) => `${file} > ${testCase.fullName}`,
  );
}

/** Fails the run when a test does not run as a test (see the module doc). */
export class NotRunReporter implements Reporter {
  readonly #runtimeSkips: RuntimeSkips;
  #vitest: Vitest | undefined;
  #lineFiltered = new Set<string>();

  constructor(runtimeSkips: RuntimeSkips = {}) {
    this.#runtimeSkips = runtimeSkips;
  }

  onInit(vitest: Vitest): void {
    this.#vitest = vitest;
  }

  onTestRunStart(specifications: readonly TestSpecification[]): void {
    this.#lineFiltered = new Set(
      specifications
        .filter((specification) => (specification.testLines ?? []).length > 0)
        .map((specification) => specification.moduleId),
    );
  }

  onTestRunEnd(
    modules: readonly TestModule[],
    _errors: unknown,
    reason: TestRunEndReason,
  ): void {
    if (reason === "interrupted" || this.#vitest === undefined) return;
    const problems = this.#problems(modules, this.#vitest);
    if (problems.length === 0) return;
    process.exitCode = 1;
    this.#vitest.logger.error(
      [
        "",
        `Every test must run (vitest.notRun.ts); ${String(problems.length)} do not:`,
        ...problems.map((problem) => `  ${problem}`),
        "",
      ].join("\n"),
    );
  }

  #problems(modules: readonly TestModule[], vitest: Vitest): string[] {
    const collected = new Map<string, string[]>();
    const problems = modules.flatMap((module) => {
      const file = relative(module.project.config.root, module.moduleId);
      collected.set(file, testIds(module, file));
      const filtered =
        this.#lineFiltered.has(module.moduleId) ||
        (module.project.config.testNamePattern ??
          vitest.config.testNamePattern) !== undefined;
      const check = { file, filtered, runtimeSkips: this.#runtimeSkips };
      return childProblems(module.children, check);
    });
    return [...problems, ...this.#staleEntries(collected)];
  }

  /** Entries of the modules the run collected that name no test of them. */
  #staleEntries(collected: ReadonlyMap<string, readonly string[]>): string[] {
    return Object.keys(this.#runtimeSkips)
      .filter((id) => {
        const tests = collected.get(id.split(" > ")[0] ?? "");
        return tests !== undefined && !tests.includes(id);
      })
      .map((id) => `${id}: listed in runtimeSkips, but no such test`);
  }
}
