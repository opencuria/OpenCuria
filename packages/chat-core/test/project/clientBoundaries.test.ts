import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/**
 * Architecture boundaries between chat-core and its clients that ESLint and
 * dependency-cruiser cannot express.
 *
 * Rules shared by the web and native clients have exactly one
 * implementation in chat-core. Clients import them; a client function
 * named like a chat-core export is a second copy of that rule.
 *
 * Clients import chat-core from its own module paths. ESLint bans every
 * re-export statement, export list, `export default name` and destructured
 * export of an object; an alias such as `export const name = coreName` (or
 * `= core.name` of a namespace import) would still hide the owner behind a
 * client-local path, so this test bans those too, and `export default` and
 * destructuring of them in case the ESLint ban moves. Prettier formats every
 * client file, so the patterns follow its layouts: a long declaration wraps
 * after `=` and inside its type annotation.
 *
 * Browser globals, Hermes syntax and framework imports in chat-core are
 * ESLint (`packageConfigs` runtime "logic") and dependency-cruiser rules.
 */
const REPO = new URL("../../../../", import.meta.url);
const CORE_SOURCES = new URL("packages/chat-core/src/", REPO);
const CLIENT_SOURCES = ["webapp/src/", "mobile/src/", "packages/client/src/"];

const CORE_SPEC = String.raw`["']@opencuria/chat-core(?:/[\w-]+)?["']`;
const CORE_IMPORT = new RegExp(
  String.raw`^[ \t]*import[ \t]+(?:type[ \t]+)?\{([^}]*)\}[ \t]*from[ \t]*${CORE_SPEC}`,
  "gm",
);
/** `import * as core from "@opencuria/chat-core/..."`: the namespace name. */
const CORE_NAMESPACE = new RegExp(
  String.raw`^[ \t]*import[ \t]+(?:type[ \t]+)?\*[ \t]+as[ \t]+(\w+)[ \t]+from[ \t]*${CORE_SPEC}`,
  "gm",
);
/**
 * The optional type annotation of a `const` (`: T`), up to its `=`. Prettier
 * wraps a long one over lines (never with a blank line inside); it holds no
 * `=` but those of `=>`.
 */
const ANNOTATION = String.raw`(?:\s*:(?:[^=\n]|=>|\n(?![ \t]*\n))*?)?`;
/** A name or a member of one (`name`, `core.name`): the first name. */
const NAME = String.raw`(\w+)(?:\??\.\w+)*`;
/** A destructuring pattern (`{ a, b: c }`, `[a]`), nested one level deep. */
const PATTERN = String.raw`\{(?:[^{}]|\{[^{}]*\})*\}|\[[^\]]*\]`;
/**
 * `export const alias = name` (typed, destructured, behind `as`, `satisfies`
 * or `!`, or not), `export type Alias = Name` (no type arguments) and
 * `export default name`, wrapped after `=` or not.
 */
const EXPORT_ALIAS = new RegExp(
  String.raw`^[ \t]*export\s+(?:(?:const\s+(?:\w+${ANNOTATION}|${PATTERN})|type\s+\w+)\s*=\s*|default\s+)${NAME}!?(?:\s+(?:as|satisfies)\s[^;\n]*)?[ \t]*;?[ \t]*$`,
  "gm",
);

/** Local names of an import list (the `as` alias where present). */
function importedNames(list: string): string[] {
  return list
    .split(",")
    .map((entry) => entry.trim().replace(/^type\s+/, ""))
    .filter(Boolean)
    .map((entry) => {
      const [name, alias] = entry.split(/\s+as\s+/);
      return (alias ?? name ?? "").trim();
    });
}

/** Exported aliases of names imported from chat-core. */
function coreAliases(source: string): string[] {
  const imported = new Set([
    ...[...source.matchAll(CORE_IMPORT)].flatMap((match) =>
      importedNames(match[1] ?? ""),
    ),
    ...[...source.matchAll(CORE_NAMESPACE)].map((match) => match[1] ?? ""),
  ]);
  return [...source.matchAll(EXPORT_ALIAS)]
    .map((match) => match[1] ?? "")
    .filter((name) => imported.has(name));
}

/**
 * A function declaration, or a function or arrow function assigned to a
 * `const` (typed or not, generic or not, wrapped after `=` or not).
 */
const FUNCTION = String.raw`(?:(?:async\s+)?function\s*\*?\s*(\w+)|const\s+(\w+)${ANNOTATION}\s*=\s*(?:async\s*)?(?:function\b|<[^<>]*>\s*\(|\())`;
/** Top-level function and arrow-function declarations, exported or not. */
const DEFINITION = new RegExp(
  String.raw`^[ \t]*(?:export[ \t]+)?${FUNCTION}`,
  "gm",
);
/** chat-core's exported functions. */
const EXPORTED_FUNCTION = new RegExp(
  String.raw`^export[ \t]+${FUNCTION}`,
  "gm",
);

function definedFunctions(source: string): string[] {
  return [...source.matchAll(DEFINITION)].map(
    (match) => match[1] ?? match[2] ?? "",
  );
}

function sourceFiles(dir: URL): string[] {
  return readdirSync(dir, { recursive: true, encoding: "utf8" }).filter(
    (path) =>
      /\.(ts|tsx|vue)$/.test(path) &&
      !/\.test\.tsx?$/.test(path) &&
      !path.split(/[\\/]/).includes("node_modules"),
  );
}

function sharedFunctions(): Set<string> {
  return new Set(
    sourceFiles(CORE_SOURCES).flatMap((path) =>
      [
        ...readFileSync(new URL(path, CORE_SOURCES), "utf8").matchAll(
          EXPORTED_FUNCTION,
        ),
      ].map((match) => match[1] ?? match[2] ?? ""),
    ),
  );
}

/** `finding(source)` of every client source file, prefixed with its path. */
function clientFindings(finding: (source: string) => string[]): string[] {
  return CLIENT_SOURCES.flatMap((root) => {
    const dir = new URL(root, REPO);
    return sourceFiles(dir).flatMap((path) =>
      finding(readFileSync(new URL(path, dir), "utf8")).map(
        (entry) => `${root}${path}: ${entry}`,
      ),
    );
  });
}

/** Client functions named like a chat-core export. */
function copiedFunctions(shared: Set<string>): (source: string) => string[] {
  return (source) =>
    definedFunctions(source).filter((name) => shared.has(name));
}

describe("client boundaries", () => {
  it("leaves every chat-core function to chat-core", () => {
    const shared = sharedFunctions();
    expect(shared).toContain("setMcpKind");
    expect(
      definedFunctions(
        "export const run: (value: string) => string = (value) => value\n" +
          "const other = async (count: number) => count\n" +
          "export const wrapped: (\n  value: string,\n) => string =\n" +
          "  (value) => value;\n" +
          "const generic = <T,>(value: T): T => value\n" +
          "export const named = function (value: string) {}\n" +
          "export function* steps() {}\n",
      ),
    ).toEqual(["run", "other", "wrapped", "generic", "named", "steps"]);
    expect(clientFindings(copiedFunctions(shared))).toEqual([]);
  });

  it("lets clients import chat-core directly instead of aliasing it", () => {
    expect(
      coreAliases(
        "import { a } from '@opencuria/chat-core/x'\nexport const b = a",
      ),
    ).toEqual(["a"]);
    expect(
      coreAliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "export const b: typeof a = a\nexport type U = T\n",
      ),
    ).toEqual(["a", "T"]);
    expect(
      coreAliases(
        "import { a } from '@opencuria/chat-core/x'\nexport default a\n",
      ),
    ).toEqual(["a"]);
    expect(
      coreAliases(
        "import * as core from '@opencuria/chat-core/x'\n" +
          "export const b = core.a\nexport type U = core.T\nexport default core.c;\n",
      ),
    ).toEqual(["core", "core", "core"]);
    expect(
      coreAliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "export const aLongNameForTheAlias: typeof a =\n  a;\n" +
          "export const b: (\n  value: number,\n) => string = a;\n" +
          "export type ALongNameForTheTypeAlias =\n  T;\n" +
          "export const c = a satisfies (value: number) => string;\n" +
          "export const d = a!\n",
      ),
    ).toEqual(["a", "a", "T", "a", "a"]);
    expect(
      coreAliases(
        "import * as core from '@opencuria/chat-core/x'\n" +
          "export const { a } = core\n" +
          "export const {\n  b: renamed,\n  c,\n} = core;\n" +
          "export const [first] = core.pairs\n",
      ),
    ).toEqual(["core", "core", "core"]);
    expect(
      coreAliases(
        "import { a, makeApi, type T } from '@opencuria/chat-core/x'\n" +
          "export const { list } = makeApi(a)\n" +
          "export const b: T =\n  a(1);\n" +
          "export type U = T<string>\n" +
          "declare module 'm' {\n  export const c: T\n}\n\nconst d = a\n",
      ),
    ).toEqual([]);
    expect(clientFindings(coreAliases)).toEqual([]);
  });
});
