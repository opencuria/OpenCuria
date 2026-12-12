/**
 * Generated TypeScript sources (written by scripts/contracts from contracts/,
 * checked for drift there), repository-relative: ESLint, Prettier, knip and
 * the coverage reports skip exactly these output folders, which
 * scripts/repo_rules/scope.py lists as generated. A hand-written folder named
 * `generated` stays in scope.
 */
export const GENERATED_SOURCES: readonly string[] = [
  "packages/chat-core/src/generated/**",
];

/** The generated sources below `workspace` (repository-relative), relative to it. */
export function generatedIn(workspace: string): string[] {
  const prefix = `${workspace}/`;
  return GENERATED_SOURCES.filter((glob) => glob.startsWith(prefix)).map(
    (glob) => glob.slice(prefix.length),
  );
}
