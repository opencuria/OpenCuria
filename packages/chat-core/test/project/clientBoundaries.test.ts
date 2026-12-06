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
 * re-export statement and export list; an alias such as
 * `export const name = coreName` would still hide the owner behind a
 * client-local path, so this test bans those too.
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
/** `export const alias = name` and `export type Alias = Name` (no type arguments). */
const EXPORT_ALIAS =
  /^[ \t]*export[ \t]+(?:const|type)[ \t]+\w+[ \t]*=[ \t]*(\w+)[ \t]*;?[ \t]*$/gm;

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
  const imported = new Set(
    [...source.matchAll(CORE_IMPORT)].flatMap((match) =>
      importedNames(match[1] ?? ""),
    ),
  );
  return [...source.matchAll(EXPORT_ALIAS)]
    .map((match) => match[1] ?? "")
    .filter((name) => imported.has(name));
}

/** Top-level function and arrow-function declarations, exported or not. */
const DEFINITION =
  /^[ \t]*(?:export[ \t]+)?(?:(?:async[ \t]+)?function[ \t]+(\w+)|const[ \t]+(\w+)[ \t]*=[ \t]*(?:async[ \t]*)?\()/gm;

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
          /^export[ \t]+(?:(?:async[ \t]+)?function[ \t]+(\w+)|const[ \t]+(\w+)[ \t]*=[ \t]*(?:async[ \t]*)?\()/gm,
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
    expect(clientFindings(copiedFunctions(shared))).toEqual([]);
  });

  it("lets clients import chat-core directly instead of aliasing it", () => {
    expect(
      coreAliases(
        "import { a } from '@opencuria/chat-core/x'\nexport const b = a",
      ),
    ).toEqual(["a"]);
    expect(clientFindings(coreAliases)).toEqual([]);
  });
});
