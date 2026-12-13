import { Linter } from "eslint";
import { describe, expect, it } from "vitest";
import {
  restrictedGlobals,
  restrictedSyntax,
  typeScriptConfigs,
} from "../../../eslint.shared";
import { BAN_CASES, type BanCase } from "./eslintBans.fixtures";

/**
 * The shared bans of eslint.shared.ts report what they are for and leave the
 * controls alone: type-checker escapes, enums, re-exports, tests that do not
 * run (skip, only, todo, fails and their option, alias and chain forms) and
 * the restricted globals. A module gets `restrictedSyntax()`, a test file
 * `restrictedSyntax({ tests: true })` as eslint.shared.ts testRules sets it.
 */
const TEST_FILE = /\.test\.|(^|\/)test\//;

/** The TypeScript parser of the shared presets (typescript-eslint's). */
function typeScriptParser(): Linter.Parser {
  const parser = typeScriptConfigs({})
    .map(({ languageOptions }) => languageOptions?.["parser"])
    .find(
      (value): value is Linter.Parser =>
        typeof value === "object" &&
        value !== null &&
        "parseForESLint" in value,
    );
  if (parser === undefined)
    throw new Error("The shared presets set no TypeScript parser");
  return parser;
}

/** What the shared bans report for a case, as `rule: message` lines. */
function reports({ code, file }: BanCase): string[] {
  const linter = new Linter({ configType: "flat" });
  const messages = linter.verify(
    code,
    [
      {
        files: ["**/*.ts"],
        languageOptions: { parser: typeScriptParser(), sourceType: "module" },
        rules: {
          ...restrictedSyntax({ tests: TEST_FILE.test(file) }),
          ...restrictedGlobals(),
        },
      },
    ],
    file,
  );
  // A case that does not parse would report nothing.
  expect(messages.filter(({ fatal }) => fatal)).toEqual([]);
  return messages.map(({ ruleId, message }) => `${String(ruleId)}: ${message}`);
}

describe("eslint.shared.ts bans", () => {
  it.each(BAN_CASES.map((banCase) => [banCase.name, banCase] as const))(
    "%s",
    (_name, banCase) => {
      expect(reports(banCase)).toHaveLength(banCase.reports);
    },
  );

  it("names the ban in each report", () => {
    const [escape] = reports({
      name: "escape",
      file: "src/x.ts",
      code: "declare const b: number;\nexport const a = b as unknown as string;\n",
      reports: 1,
    });

    expect(escape).toBe(
      "no-restricted-syntax: No `as unknown as T`: build a value of the type (a typed test double) or narrow it.",
    );
  });
});
