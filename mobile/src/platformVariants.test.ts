import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/**
 * Shared code imports a platform pair by its default path (`./X`): TypeScript
 * checks the import against the default file `X.tsx`, and Metro resolves it
 * to `X.android.tsx` on Android (`X.ios.tsx` on iOS). Every value the default
 * file exports must exist in each platform variant, or the import is
 * undefined on that platform. Platform-only helpers live in `.ios`/`.android`
 * modules that only that platform's files import (dependency-cruiser).
 *
 * ESLint bans re-exports and export lists, so a module's exports are its
 * `export <declaration>` statements.
 */
const SOURCES = new URL("./", import.meta.url);
const VARIANT = /^(.+)\.(ios|android)\.(tsx?)$/;
const VALUE_EXPORT =
  /^export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|const|let|class)\s+([\w$]+)/gm;

function sourceFiles(dir: URL, prefix = ""): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? sourceFiles(new URL(`${entry.name}/`, dir), `${prefix}${entry.name}/`)
      : [`${prefix}${entry.name}`],
  );
}

function valueExports(path: string): string[] {
  const source = readFileSync(new URL(path, SOURCES), "utf8");
  return [...source.matchAll(VALUE_EXPORT)].map((match) => match[1] ?? "");
}

/** `[default file, platform variant]` for every variant with a default file. */
function platformPairs(): [string, string][] {
  const files = new Set(sourceFiles(SOURCES));
  return [...files].flatMap((file): [string, string][] => {
    const match = VARIANT.exec(file);
    if (!match) return [];
    const base = match[1] ?? "";
    const defaults = [`${base}.tsx`, `${base}.ts`].filter((path) =>
      files.has(path),
    );
    return defaults.map((path) => [path, file]);
  });
}

/** Values the default file exports that `variant` lacks, as messages. */
function missingExports([base, variant]: [string, string]): string[] {
  const names = new Set(valueExports(variant));
  return valueExports(base)
    .filter((name) => !names.has(name))
    .map((name) => `${variant}: ${name} (exported by ${base})`);
}

describe("platform variants", () => {
  it("finds the platform pairs", () => {
    expect(platformPairs()).toContainEqual([
      "ui/controls.tsx",
      "ui/controls.android.tsx",
    ]);
  });

  it("export every value of their default file", () => {
    expect(platformPairs().flatMap(missingExports)).toEqual([]);
  });
});
