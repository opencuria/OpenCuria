import { readdirSync, readFileSync } from "node:fs";
import ts from "typescript";
import { describe, expect, it } from "vitest";

/**
 * Shared code imports a platform pair by its default path (`./X`): TypeScript
 * and knip check the import against the default file `X.tsx` (the iOS code),
 * and Metro resolves it to `X.android.tsx` on Android. Both files export the
 * same values, so every import exists on each platform and an export knip
 * finds unused in the default file is unused on Android too (knip takes the
 * variants as entries and checks none of their exports). Helpers only one
 * platform uses live in `.ios`/`.android` modules that only that platform's
 * files import (dependency-cruiser).
 *
 * The exports are read with the TypeScript parser, in every export form
 * (destructured names, export lists, `export default`), although ESLint bans
 * re-exports and export lists.
 */
const SOURCES = new URL("../../src/", import.meta.url);
const VARIANT = /^(.+)\.(ios|android)\.(tsx?)$/;

function sourceFiles(dir: URL, prefix = ""): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? sourceFiles(new URL(`${entry.name}/`, dir), `${prefix}${entry.name}/`)
      : [`${prefix}${entry.name}`],
  );
}

function hasModifier(node: ts.Node, kind: ts.SyntaxKind): boolean {
  return (
    ts.canHaveModifiers(node) &&
    (ts.getModifiers(node) ?? []).some((modifier) => modifier.kind === kind)
  );
}

/** The names a binding declares (`a`, `{ a, b: c }`, `[a, ...rest]`). */
function boundNames(name: ts.BindingName): string[] {
  if (ts.isIdentifier(name)) return [name.text];
  const elements: readonly ts.ArrayBindingElement[] = name.elements;
  return elements.flatMap((element) =>
    ts.isBindingElement(element) ? boundNames(element.name) : [],
  );
}

type NamedValue =
  | ts.FunctionDeclaration
  | ts.ClassDeclaration
  | ts.EnumDeclaration
  | ts.ModuleDeclaration
  | ts.ImportEqualsDeclaration;

function isNamedValue(statement: ts.Statement): statement is NamedValue {
  return (
    ts.isFunctionDeclaration(statement) ||
    ts.isClassDeclaration(statement) ||
    ts.isEnumDeclaration(statement) ||
    ts.isModuleDeclaration(statement) ||
    ts.isImportEqualsDeclaration(statement)
  );
}

/** The values an `export` declaration declares (interfaces and types are none). */
function declaredValues(statement: ts.Statement): string[] {
  if (ts.isVariableStatement(statement)) {
    return statement.declarationList.declarations.flatMap((declarator) =>
      boundNames(declarator.name),
    );
  }
  if (isNamedValue(statement)) {
    return statement.name === undefined ? [] : [statement.name.text];
  }
  if (
    ts.isInterfaceDeclaration(statement) ||
    ts.isTypeAliasDeclaration(statement)
  ) {
    return [];
  }
  throw new Error(`unknown export form: ${statement.getText()}`);
}

/** `export { a, b as c }`, `export * as d from`, `export * from` (no types). */
function listedValues(node: ts.ExportDeclaration): string[] {
  const clause = node.exportClause;
  if (node.isTypeOnly) return [];
  if (clause === undefined) {
    return [`* from ${node.moduleSpecifier?.getText() ?? ""}`];
  }
  if (ts.isNamespaceExport(clause)) return [clause.name.text];
  return clause.elements
    .filter((element) => !element.isTypeOnly)
    .map((element) => element.name.text);
}

function statementValues(statement: ts.Statement): string[] {
  if (ts.isExportAssignment(statement)) {
    return [statement.isExportEquals === true ? "export=" : "default"];
  }
  if (ts.isExportDeclaration(statement)) return listedValues(statement);
  if (!hasModifier(statement, ts.SyntaxKind.ExportKeyword)) return [];
  return hasModifier(statement, ts.SyntaxKind.DefaultKeyword)
    ? ["default"]
    : declaredValues(statement);
}

/** The names a module exports as values, in every export form. */
function exportedValues(path: string, source: string): string[] {
  const file = ts.createSourceFile(
    path,
    source,
    ts.ScriptTarget.Latest,
    true,
    path.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  return file.statements.flatMap(statementValues);
}

function valueExports(path: string): string[] {
  return exportedValues(path, readFileSync(new URL(path, SOURCES), "utf8"));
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

/** Values only one file of the pair exports, as messages. */
function exportDifferences([base, variant]: [string, string]): string[] {
  const baseNames = new Set(valueExports(base));
  const variantNames = new Set(valueExports(variant));
  return [
    ...[...baseNames]
      .filter((name) => !variantNames.has(name))
      .map((name) => `${variant} lacks ${name} (exported by ${base})`),
    ...[...variantNames]
      .filter((name) => !baseNames.has(name))
      .map((name) => `${variant} exports ${name}, which ${base} lacks`),
  ];
}

describe("platform variants", () => {
  it("finds the platform pairs", () => {
    expect(platformPairs()).toContainEqual([
      "ui/controls.tsx",
      "ui/controls.android.tsx",
    ]);
  });

  it("reads every export form", () => {
    expect(
      exportedValues(
        "module.tsx",
        "export function a() {}\nexport async function* b() {}\n" +
          "export class C {}\nexport enum D {}\n" +
          "export const e = 1,\n  { f, g: h } = source,\n  [i, , ...j] = list;\n" +
          "export let k = 1;\nexport var l = 1;\n" +
          "export declare const m: number;\n" +
          "export const { n } = { n: <b /> };\n" +
          "export default function O() {}\n" +
          "export type P = string;\nexport interface Q {}\n" +
          "export { r, s as t, type U };\nexport type { V } from './v';\n" +
          "export * as w from './w';\nexport * from './x';\n",
      ),
    ).toEqual([
      "a",
      "b",
      "C",
      "D",
      "e",
      "f",
      "h",
      "i",
      "j",
      "k",
      "l",
      "m",
      "n",
      "default",
      "r",
      "t",
      "w",
      "* from './x'",
    ]);
    expect(exportedValues("module.ts", "const a = 1;\nexport = a;\n")).toEqual([
      "export=",
    ]);
  });

  it("export the same values as their default file", () => {
    expect(platformPairs().flatMap(exportDifferences)).toEqual([]);
  });
});
