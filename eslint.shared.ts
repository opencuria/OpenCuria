/**
 * ESLint rules shared by every TypeScript workspace (webapp, mobile, packages):
 * size and complexity budgets, architecture bans, suppression hygiene and the
 * strict typescript-eslint presets. Workspace configs add their framework
 * plugins and the few owner exceptions as narrow, file-scoped blocks.
 */
import js from "@eslint/js";
import comments from "@eslint-community/eslint-plugin-eslint-comments/configs";
import type { Linter } from "eslint";
import { globalIgnores } from "eslint/config";
import prettier from "eslint-config-prettier/flat";
import globals from "globals";
import tseslint from "typescript-eslint";
import { relative } from "node:path";
import { collectionPlugin } from "./eslint.collection";
import { generatedIn } from "./generated";

/** typescript-eslint presets every workspace applies to its TypeScript and Vue files. */
export const TYPE_SCRIPT_PRESETS = [
  "strictTypeChecked",
  "stylisticTypeChecked",
] as const;

const TS_FILES = ["**/*.{ts,tsx,mts,cts}"];
const JS_FILES = ["**/*.{js,mjs,cjs}"];

/** Tests and test-only support code (fixtures, mocks, harness setup). */
export const TEST_FILES = [
  "**/*.test.{ts,tsx,mts,js,mjs,cjs}",
  "**/*.fixtures.{ts,tsx}",
  "**/test/**",
  "**/test-mocks/**",
  "**/testUtils.{ts,tsx}",
  "**/test-vite.config.ts",
];

/**
 * typescript-eslint's `no-unsafe-*` rules (part of strictTypeChecked).
 * `@vue/eslint-config-typescript` turns them off for every webapp file
 * (`allowComponentTypeUnsafety`), because typescript-eslint cannot read the
 * types of `.vue` modules; the webapp turns them on again where it can.
 */
export const NO_UNSAFE_RULES: Linter.RulesRecord = {
  "@typescript-eslint/no-unsafe-argument": "error",
  "@typescript-eslint/no-unsafe-assignment": "error",
  "@typescript-eslint/no-unsafe-call": "error",
  "@typescript-eslint/no-unsafe-member-access": "error",
  "@typescript-eslint/no-unsafe-return": "error",
};

/** Workspace names apps and packages must never import (see restrictedImports). */
export const APP_PACKAGES = {
  webapp: "opencuria",
  mobile: "@opencuria/mobile",
} as const;

const BUDGETS: Linter.RulesRecord = {
  complexity: ["error", { max: 10 }],
  "max-depth": ["error", { max: 4 }],
  "max-params": ["error", { max: 4 }],
  "max-statements": ["error", { max: 30 }],
  "max-nested-callbacks": ["error", { max: 3 }],
  "max-lines-per-function": [
    "error",
    { max: 80, skipBlankLines: true, skipComments: true, IIFEs: true },
  ],
};

/** Vue single-file component budgets, applied by the webapp with eslint-plugin-vue. */
export const VUE_BUDGETS: Linter.RulesRecord = {
  "vue/max-template-depth": ["error", { maxDepth: 8 }],
  "vue/max-props": ["error", { maxProps: 12 }],
  "vue/max-lines-per-block": ["error", { template: 250, script: 400 }],
};

const NOT_RUN =
  "Every test runs: no skipped, focused, todo or expected-to-fail tests; fix or delete the test.";

const RESTRICTED_GLOBALS = {
  fetch: "Only packages/client calls fetch; use its REST client.",
  localStorage:
    "Only webapp/src/lib/browserStorage.ts touches browser storage; use its typed keys.",
  sessionStorage:
    "Only webapp/src/lib/browserStorage.ts touches browser storage; use its typed keys.",
  alert: "Use the app's dialogs or toasts instead of blocking browser dialogs.",
  confirm:
    "Use a confirmation dialog component instead of blocking browser dialogs.",
  // Jest's skipped and focused tests (Vitest has no such globals).
  xit: NOT_RUN,
  xtest: NOT_RUN,
  xdescribe: NOT_RUN,
  fit: NOT_RUN,
  fdescribe: NOT_RUN,
} as const;

export type RestrictedGlobal = keyof typeof RESTRICTED_GLOBALS;

/**
 * Globals only browsers have. chat-core and client run unchanged in the
 * browser and on Hermes (React Native), so they never use them.
 */
const DOM_ONLY_GLOBALS = {
  window: "Shared packages also run on Hermes: no `window`.",
  document: "Shared packages also run on Hermes: no `document`.",
  navigator: "Shared packages also run on Hermes: no `navigator`.",
  DragEvent: "Drag and drop is a client concern; pass plain data in.",
  DataTransfer: "Drag and drop is a client concern; pass plain data in.",
} as const;

/** chat-core is pure logic: reading files, blobs and base64 is left to its clients. */
const CLIENT_IO_GLOBALS = {
  File: "chat-core is pure logic: clients read files and pass plain data in.",
  Blob: "chat-core is pure logic: clients read blobs and pass plain data in.",
  btoa: "chat-core is pure logic: encode in the client.",
  atob: "chat-core is pure logic: decode in the client.",
} as const;

/** Hermes (React Native) rejects Unicode property escapes in regular expressions. */
const HERMES_SYNTAX_SELECTORS = [
  {
    selector: String.raw`Literal[regex.pattern=/\\[pP]\{/]`,
    message: "Hermes has no Unicode property escapes (`\\p{…}`).",
  },
  {
    selector: String.raw`:matches(NewExpression, CallExpression)[callee.name="RegExp"] > Literal[value=/\\[pP]\{/]`,
    message: "Hermes has no Unicode property escapes (`\\p{…}`).",
  },
];

const GLOBAL_OBJECTS = ["window", "globalThis", "self"];

/**
 * Bans browser globals that encode architecture rules, both as bare names and
 * as properties of the global object. Owner modules pass the names they own;
 * `extra` adds bans of a workspace (e.g. DOM-only globals in shared packages).
 */
export function restrictedGlobals(
  allowed: readonly RestrictedGlobal[] = [],
  extra: Readonly<Record<string, string>> = {},
): Linter.RulesRecord {
  const banned = [
    ...Object.entries(RESTRICTED_GLOBALS).filter(
      ([name]) => !allowed.includes(name as RestrictedGlobal),
    ),
    ...Object.entries(extra),
  ];
  return {
    "no-restricted-globals": [
      "error",
      ...banned.map(([name, message]) => ({ name, message })),
    ],
    "no-restricted-properties": [
      "error",
      ...GLOBAL_OBJECTS.flatMap((object) =>
        banned.map(([property, message]) => ({ object, property, message })),
      ),
    ],
  };
}

const RE_EXPORT_SELECTORS = [
  {
    selector: "ExportAllDeclaration",
    message: "No `export *`: import from the defining module.",
  },
  {
    selector: "ExportNamedDeclaration[source]",
    message: "No re-exports: import from the defining module.",
  },
  {
    selector: "ExportNamedDeclaration[source=null][declaration=null]",
    message:
      "Export at the declaration (`export function`, `export const`), never an import.",
  },
  {
    // `export default name` re-exports an import (or a local) under a new
    // module path; ambient `declare module` blocks are no Program children.
    selector:
      "Program > ExportDefaultDeclaration > :matches(Identifier, MemberExpression), Program > ExportDefaultDeclaration > :matches(TSAsExpression, TSSatisfiesExpression, TSNonNullExpression) > :matches(Identifier, MemberExpression)",
    message:
      "Export at the declaration (`export default function`, `export default {...}`), never a name: import from the defining module.",
  },
  {
    // `export const { a } = imported` re-exports members of an existing
    // object, `export const { a } = { ...imported }` of a literal that holds
    // them; destructuring a factory call's result stays allowed.
    selector:
      "ExportNamedDeclaration > VariableDeclaration > VariableDeclarator:matches([id.type='ObjectPattern'], [id.type='ArrayPattern']):matches([init.type=/^(Identifier|MemberExpression|ObjectExpression|ArrayExpression)$/], [init.expression.type=/^(Identifier|MemberExpression|ObjectExpression|ArrayExpression)$/])",
    message:
      "No destructured export of an existing object or a literal (`export const { a } = b`): import from the defining module, or export each name at its declaration.",
  },
];

const ENUM_SELECTOR = {
  selector: "TSEnumDeclaration",
  message: "Use a union of literals or an `as const` object instead of `enum`.",
};

/**
 * Type assertions that switch the checker off instead of narrowing a value
 * (`as any` is no-explicit-any's in `<script>`, TEMPLATE_TYPE_ESCAPE_SELECTORS'
 * in a Vue template): build a typed value, a typed test double or narrow the
 * input instead.
 */
const TYPE_ESCAPE_SELECTORS = [
  {
    selector:
      "TSAsExpression[expression.type='TSAsExpression'][expression.typeAnnotation.type='TSUnknownKeyword']",
    message:
      "No `as unknown as T`: build a value of the type (a typed test double) or narrow it.",
  },
  {
    selector:
      "TSAsExpression[typeAnnotation.type='TSNeverKeyword'], TSAsExpression[typeAnnotation.type='TSArrayType'][typeAnnotation.elementType.type='TSNeverKeyword']",
    message:
      "No `as never`: build a value of the expected type (a typed test double).",
  },
];

interface SyntaxBan {
  selector: string;
  message: string;
}

/**
 * What typescript-eslint's script rules ban and a Vue template expression
 * could still hold: typescript-eslint never sees templates. Template
 * traversal does not enter binding annotations or type arguments, so those
 * are banned whole: an `any` inside them would pass every other selector.
 */
const TEMPLATE_TYPE_ESCAPE_SELECTORS: readonly SyntaxBan[] = [
  ...TYPE_ESCAPE_SELECTORS,
  {
    selector: "TSAnyKeyword",
    message:
      "No `any` in a template (no-explicit-any cannot see it): type the value in `<script>`.",
  },
  {
    selector:
      ":matches(Identifier, ObjectPattern, ArrayPattern, RestElement, AssignmentPattern)[typeAnnotation]",
    message:
      "No type annotation on a template binding (ESLint cannot read it): the emits type a handler's parameters, or move a typed handler to `<script>`.",
  },
  {
    selector:
      ":matches(CallExpression, NewExpression, TaggedTemplateExpression)[typeArguments], TSInstantiationExpression",
    message:
      "No type arguments in a template (ESLint cannot read them): call a typed function of `<script>`.",
  },
  {
    selector: "TSNonNullExpression",
    message:
      "No non-null assertion in a template (no-non-null-assertion cannot see it): narrow with `v-if` or a computed value.",
  },
  {
    selector: "TSTypeAssertion",
    message:
      "No `<T>value` assertion in a template: `as` only, as consistent-type-assertions asks in `<script>`.",
  },
];

/**
 * The script bans a Vue template expression can break as well: the core rules
 * see only `<script>`, eslint-plugin-vue's `vue/*` twins see the template.
 * Templates may call `console` (a Vue template global) and hold TypeScript
 * (`tsSyntaxInTemplates`); the other banned globals are no template globals,
 * so vue-tsc rejects them there.
 */
export const VUE_TEMPLATE_BANS: Linter.RulesRecord = {
  "vue/no-console": "error",
  "vue/no-restricted-syntax": ["error", ...TEMPLATE_TYPE_ESCAPE_SELECTORS],
};

const TEST_API = "/^(it|test|describe|suite|bench)$/";
/**
 * A call of the test API (`names`), through up to three members
 * (TEST_API_SELECTORS ban longer chains in tests): `it(...)`,
 * `it.concurrent(...)`, `it.each(rows)(...)`, `it.concurrent.for(rows)(...)`
 * and ``it.each`table`(...)``.
 */
function apiCall(names: string): string {
  return `CallExpression:matches(${[
    "callee",
    "callee.object",
    "callee.object.object",
    "callee.object.object.object",
    "callee.callee.object",
    "callee.callee.object.object",
    "callee.callee.object.object.object",
    "callee.tag.object",
    "callee.tag.object.object",
    "callee.tag.object.object.object",
  ]
    .map((path) => `[${path}.name=${names}]`)
    .join(", ")})`;
}
const TEST_CALL = apiCall(TEST_API);
/** The body of a suite: `describe("...", () => { <here> })`, `describe.each(rows)(...)`. */
const SUITE_BODY = `${apiCall("/^(describe|suite)$/")} > :function > BlockStatement`;
/**
 * A skip call without a condition: `skip()`, `context.skip()`, a note only
 * or a constant condition. Vitest's `context.skip(condition, note)` skips on
 * a condition; other `skip(count)` APIs take a number.
 */
const SKIP_CALL = [
  "CallExpression:matches([callee.name='skip'], [callee.property.name='skip'])",
  ":matches([arguments.length=0], [arguments.0.type='TemplateLiteral'], [arguments.0.value=type(string)], [arguments.0.value=true])",
].join("");
/** Where a skip call runs on a condition only: an `if` branch, `?:`, `&&`/`||`. */
const CONDITIONAL_CALL = [
  "IfStatement > ExpressionStatement > CallExpression",
  "IfStatement > BlockStatement > ExpressionStatement > CallExpression",
  "IfStatement > ReturnStatement > CallExpression",
  "IfStatement > BlockStatement > ReturnStatement > CallExpression",
  "SwitchCase > ExpressionStatement > CallExpression",
  "ConditionalExpression > CallExpression.consequent",
  "ConditionalExpression > CallExpression.alternate",
  "LogicalExpression > CallExpression.right",
].join(", ");

/**
 * Tests that do not run (Vitest and Jest): `it.skip`, `describe.only`,
 * `it.todo`, `test.skipIf(...)`, `it.concurrent.skip`, an `only` or `todo`
 * option, a constant `skip` option and a skip call outside a condition (in a
 * test, a hook or a helper, as a statement, a return value or an arrow's
 * body), and tests whose failure passes (Vitest's `it.fails` and `fails`
 * option, Jest's `test.failing`). A test whose environment lacks a tool may
 * still skip on a condition (`{ skip: !DESKTOP }`, `if (!tool)
 * context.skip(...)`); Jest's `xit`/`fit` globals are RESTRICTED_GLOBALS.
 */
const NOT_RUN_SELECTORS: readonly SyntaxBan[] = [
  {
    selector: `MemberExpression[property.name=/^(skip|only|todo|skipIf|runIf|fails|failing)$/]:matches([object.name=${TEST_API}], [object.object.name=${TEST_API}], [object.object.object.name=${TEST_API}])`,
    message: NOT_RUN,
  },
  {
    selector: [
      `${TEST_CALL} > ObjectExpression > Property[key.name=/^(only|todo|fails)$/]`,
      `${TEST_CALL} > ObjectExpression > Property[key.name='skip']:matches([value.type='Literal'], [value.type='TemplateLiteral'], [value.type='UnaryExpression'][value.argument.type='Literal'])`,
    ].join(", "),
    message: NOT_RUN,
  },
  {
    // `it.skip(...)` itself is the first selector's.
    selector: `${SKIP_CALL}:not(${TEST_CALL}, ${CONDITIONAL_CALL})`,
    message: NOT_RUN,
  },
];

const TEST_API_SHAPE =
  "In tests, it/test/describe/suite/bench name only the test API, imported under those names, and are only called or chained (`it.each(...)`): no alias, local of that name, `extend` or computed member, so the not-run bans read every test.";
const TEST_OPTIONS =
  "Test options are an object literal with plain keys, a timeout a number literal, so the not-run bans read them.";
const TEST_BODY =
  "Every test and suite has a body (a function literal): without one it runs nothing and passes.";
/**
 * Calls of the test API without a body of their own: builders of a test
 * function or fixture, and `todo` (NOT_RUN_SELECTORS ban it already).
 */
const BODILESS_CALLS = "/^(each|for|skipIf|runIf|extend|scoped|todo)$/";
const TEST_MODULES = ":matches([value='vitest'], [value='@jest/globals'])";
/** A member of the test API, up to three levels: `it.each`, `it.concurrent.skip`. */
const TEST_MEMBER = `MemberExpression:matches([object.name=${TEST_API}], [object.object.name=${TEST_API}], [object.object.object.name=${TEST_API}])`;
/** Where a test API expression is used as the API: called, chained or tagged. */
const CHAINED =
  "CallExpression > .callee, MemberExpression > .object, TaggedTemplateExpression > .tag";

/**
 * Tests use the test API in the forms NOT_RUN_SELECTORS read: by its own
 * names, called or chained, with literal options. An alias (`const t = it`),
 * a renamed, namespace or run-time import, an extended API
 * (`test.extend(...)`), a computed member (`it["fails"]`) or options held by
 * a variable, a spread or a computed key would hide a skipped, focused or
 * expected-to-fail test from them; a test without a body runs nothing. Test
 * files only: production code may use the names (`pattern.test(value)`, a
 * `describe` resolver).
 */
const TEST_API_SELECTORS: readonly SyntaxBan[] = [
  {
    selector: `Identifier[name=${TEST_API}]:not(${[
      "CallExpression > .callee",
      "MemberExpression > .object",
      "MemberExpression[computed=false] > .property",
      "Property[computed=false] > .key",
      "MethodDefinition[computed=false] > .key",
      "PropertyDefinition[computed=false] > .key",
      "TSPropertySignature[computed=false] > .key",
      "TSMethodSignature[computed=false] > .key",
      "ImportSpecifier > *",
      "TSQualifiedName > .right",
      "TSTypeQuery > .exprName",
    ].join(", ")})`,
    message: TEST_API_SHAPE,
  },
  {
    // A member chain of the test API ends in a call: `it.concurrent` alone is
    // an alias.
    selector: `${TEST_MEMBER}:not(${CHAINED})`,
    message: TEST_API_SHAPE,
  },
  {
    // `it.each(rows)` and ``it.each`table` `` make a test function: call it.
    selector: [
      `CallExpression:matches([callee.object.name=${TEST_API}], [callee.object.object.name=${TEST_API}], [callee.object.object.object.name=${TEST_API}])[callee.property.name=/^(each|for|skipIf|runIf)$/]:not(${CHAINED})`,
      `TaggedTemplateExpression:matches([tag.object.name=${TEST_API}], [tag.object.object.name=${TEST_API}], [tag.object.object.object.name=${TEST_API}]):not(${CHAINED})`,
    ].join(", "),
    message: TEST_API_SHAPE,
  },
  {
    selector: `${TEST_MEMBER}:matches([property.name='extend'], [computed=true])`,
    message: TEST_API_SHAPE,
  },
  {
    // Every longer chain holds a fourth member: `it.concurrent.concurrent.concurrent.only`.
    selector: `MemberExpression[object.object.object.object.name=${TEST_API}]`,
    message:
      "Chain at most three test API members (`it.concurrent.skip`), so the not-run bans read them.",
  },
  {
    selector: [
      `ImportDeclaration:matches([source.value='vitest'], [source.value='@jest/globals']) > :matches(ImportNamespaceSpecifier, ImportDefaultSpecifier, ImportSpecifier[imported.name=${TEST_API}]:not([local.name=${TEST_API}]))`,
      `CallExpression[callee.name='require'] > Literal.arguments${TEST_MODULES}`,
      `ImportExpression > Literal.source${TEST_MODULES}`,
      `MemberExpression[property.name=${TEST_API}]:matches([object.name='globalThis'], [object.name='global'], [object.name='window'], [object.name='self'])`,
    ].join(", "),
    message: TEST_API_SHAPE,
  },
  {
    selector: `${TEST_CALL} > .arguments:not(:first-child):not(ObjectExpression, ArrowFunctionExpression, FunctionExpression, Literal[value=type(number)])`,
    message: TEST_OPTIONS,
  },
  {
    selector: `${TEST_CALL} > ObjectExpression > :matches(SpreadElement, Property[computed=true], Property[key.type!='Identifier'])`,
    message: TEST_OPTIONS,
  },
  {
    // Vitest runs `it("name")` as an empty test that passes.
    selector: `${TEST_CALL}:not([callee.property.name=${BODILESS_CALLS}], [arguments.1.type=/^(ArrowFunctionExpression|FunctionExpression)$/], [arguments.2.type=/^(ArrowFunctionExpression|FunctionExpression)$/])`,
    message: TEST_BODY,
  },
];

/**
 * Every test and suite is registered whatever the environment: a test
 * registered on a condition (`if (DESKTOP) it(...)`, `cond && it(...)`, a
 * loop over rows, a helper called on a condition) never runs where the
 * condition fails, and no runner or not-run reporter can report a test it
 * never got. So a registration is a statement of its module or of its
 * suite's body, and a suite body holds no control flow (an early `return`
 * would drop what follows). Rows of cases go to `.each`/`.for`, which fail
 * on an empty table (vitest.setup.ts; Jest's own) and never depend on the
 * environment (eslint.collection.ts); a test that needs what CI lacks skips
 * itself at run time (vitest.notRun.ts `runtimeSkips`). Tests run in random
 * order (vitest.shared.ts, Jest's `randomize`), so a test that needs another's
 * leftovers fails on some seed: no suite or test opts out.
 */
const REGISTRATION_SELECTORS: readonly SyntaxBan[] = [
  {
    selector: `${TEST_CALL}:not(${[
      "CallExpression > .callee",
      "Program > ExpressionStatement > .expression",
      `${SUITE_BODY} > ExpressionStatement > .expression`,
    ].join(", ")})`,
    message:
      "Register each test and suite by a statement of its module or its suite's body, never under `if`, `?:`, `&&`, a loop, `try` or in a helper: a test registered on a condition never runs where it fails, and no runner reports a test it never got. Rows of cases go to `.each`/`.for`.",
  },
  {
    selector: `${SUITE_BODY} > :not(${[
      "ExpressionStatement",
      "VariableDeclaration",
      "FunctionDeclaration",
      "ClassDeclaration",
      "TSTypeAliasDeclaration",
      "TSInterfaceDeclaration",
    ].join(", ")})`,
    message:
      "A suite body declares and registers only (no `if`, `return`, loop or `try`): tests after an early return are never registered, and no runner reports a test it never got.",
  },
  {
    selector: `${TEST_CALL} > ObjectExpression > Property[key.name='shuffle']`,
    message:
      "Tests run in random order (vitest.shared.ts): no `shuffle` option; make each test independent of the others' leftovers.",
  },
];

/**
 * Bans re-exports, enums, type-checker escapes (`as unknown as`, `as never`)
 * and tests that do not run; only shadcn-vue library folders may re-export.
 * `tests` adds the test-API and registration bans of test files, `extra`
 * bans of a workspace (e.g. syntax Hermes rejects).
 */
export function restrictedSyntax(
  options: {
    allowReExports?: boolean;
    tests?: boolean;
    extra?: readonly SyntaxBan[];
  } = {},
): Linter.RulesRecord {
  const selectors = [
    ...(options.allowReExports ? [] : RE_EXPORT_SELECTORS),
    ENUM_SELECTOR,
    ...TYPE_ESCAPE_SELECTORS,
    ...NOT_RUN_SELECTORS,
    ...(options.tests
      ? [...TEST_API_SELECTORS, ...REGISTRATION_SELECTORS]
      : []),
    ...(options.extra ?? []),
  ];
  return { "no-restricted-syntax": ["error", ...selectors] };
}

/**
 * VueUse composables that persist state in browser storage. They would bypass
 * webapp/src/lib/browserStorage.ts, the single owner of browser storage, which
 * itself needs none of them.
 */
const STORAGE_COMPOSABLES = {
  name: "@vueuse/core",
  importNames: [
    "useLocalStorage",
    "useSessionStorage",
    "useStorage",
    "useStorageAsync",
  ],
  message: RESTRICTED_GLOBALS.localStorage,
};

/**
 * Vue's async components render nothing when their code does not load (a
 * dropped connection, an update that replaced the files of an open tab).
 * webapp/src/components/common/lazyComponent.ts, their single owner, shows it.
 */
const ASYNC_COMPONENTS = {
  name: "vue",
  importNames: ["defineAsyncComponent"],
  message:
    "Load components with lazyComponent or lazyDialog (webapp/src/components/common/lazyComponent.ts), which show a failed load.",
};

/**
 * Bans imports of the given app packages, deep imports into package internals,
 * relative paths into another workspace, VueUse's storage composables and Vue's
 * async components; their owner passes `allowAsyncComponents`.
 */
export function restrictedImports(
  foreignApps: readonly string[],
  options: { allowAsyncComponents?: boolean } = {},
): Linter.RulesRecord {
  const appMessage =
    "Apps never import each other, and packages never import apps.";
  return {
    "no-restricted-imports": [
      "error",
      {
        paths: [
          ...foreignApps.map((name) => ({ name, message: appMessage })),
          STORAGE_COMPOSABLES,
          ...(options.allowAsyncComponents ? [] : [ASYNC_COMPONENTS]),
        ],
        patterns: [
          ...(foreignApps.length > 0
            ? [
                {
                  group: foreignApps.map((name) => `${name}/**`),
                  message: appMessage,
                },
              ]
            : []),
          {
            regex: "^@opencuria/[^/]+/(src|test)(/|$)",
            message:
              "Import a package through its exports (`@opencuria/<package>/<module>`), not its internals.",
          },
          {
            regex: "^(\\.\\./)+(webapp|mobile|packages)/",
            message:
              "Never reach into another workspace by relative path; depend on its package.",
          },
        ],
      },
    ],
  };
}

/** Presets for every linted file; place them before framework and TypeScript presets. */
export const baseConfigs: Linter.Config[] = [
  {
    name: "shared/linter-options",
    linterOptions: {
      reportUnusedDisableDirectives: "error",
      reportUnusedInlineConfigs: "error",
    },
  },
  { ...js.configs.recommended, name: "shared/eslint-recommended" },
  { ...comments.recommended, name: "shared/eslint-comments" },
];

/**
 * Budgets, bans and suppression hygiene for every linted file. Place them
 * after all presets so no preset can relax a budget or a ban; owner
 * exceptions follow as narrow, file-scoped blocks.
 */
export function architectureRules(
  foreignApps: readonly string[],
): Linter.Config[] {
  return [
    {
      name: "shared/architecture",
      rules: {
        ...BUDGETS,
        ...restrictedGlobals(),
        ...restrictedImports(foreignApps),
        ...restrictedSyntax(),
        "no-console": "error",
        "no-eval": "error",
        "no-caller": "error",
        "no-iterator": "error",
        "no-useless-rename": "error",
        "no-unassigned-vars": "error",
        "@eslint-community/eslint-comments/require-description": "error",
        "@eslint-community/eslint-comments/no-unlimited-disable": "error",
        "@eslint-community/eslint-comments/no-unused-disable": "error",
        "@eslint-community/eslint-comments/no-use": [
          "error",
          { allow: ["eslint-disable-next-line", "eslint-disable-line"] },
        ],
      },
    },
  ];
}

/** Type-aware rules beyond the presets (they replace oxlint's former checks). */
export const TYPE_SCRIPT_RULES: Linter.RulesRecord = {
  "@typescript-eslint/require-array-sort-compare": "error",
  "@typescript-eslint/no-unnecessary-parameter-property-assignment": "error",
  "@typescript-eslint/no-useless-empty-export": "error",
};

/**
 * Strict type-checked typescript-eslint presets for plain TypeScript
 * workspaces (mobile, packages). The webapp applies the same presets through
 * @vue/eslint-config-typescript so that `.vue` files are covered too.
 */
export function typeScriptConfigs(
  parserOptions: Linter.ParserOptions,
): Linter.Config[] {
  const presets = TYPE_SCRIPT_PRESETS.flatMap(
    (name) => tseslint.configs[name] as Linter.Config[],
  );
  return [
    ...presets.map((config) => ({ ...config, files: TS_FILES })),
    {
      name: "shared/typescript",
      files: TS_FILES,
      languageOptions: { parserOptions },
      rules: TYPE_SCRIPT_RULES,
    },
  ];
}

/**
 * Tests get the test-API bans on top of the shared syntax bans (place this
 * after every block that sets no-restricted-syntax) and read no environment
 * while their file is collected (eslint.collection.ts), are exempt from the
 * function length budget (the file budget bounds them) and may call
 * `require()`: `jest.mock` factories are hoisted above the imports, so they
 * load their modules with `require`.
 */
export const testRules: Linter.Config = {
  name: "shared/tests",
  files: TEST_FILES,
  plugins: { opencuria: collectionPlugin },
  rules: {
    ...restrictedSyntax({ tests: true }),
    "opencuria/collection-reads-no-environment": "error",
    "max-lines-per-function": "off",
    "@typescript-eslint/no-require-imports": "off",
  },
};

/** Prettier owns formatting: turns off every formatting rule. Apply last. */
export const formattingOff: Linter.Config = {
  ...prettier,
  name: "shared/formatting-off",
};

/**
 * Where a shared package runs, which decides the globals and syntax it may use:
 * `node` is a Node program (computer-use); `client` runs in the browser and on
 * Hermes and may do I/O (client); `logic` runs there too but is pure logic
 * (chat-core).
 */
export type PackageRuntime = "node" | "client" | "logic";

const RUNTIME_GLOBALS: Record<
  PackageRuntime,
  Readonly<Record<string, string>>
> = {
  node: {},
  client: DOM_ONLY_GLOBALS,
  logic: { ...DOM_ONLY_GLOBALS, ...CLIENT_IO_GLOBALS },
};

/**
 * The whole config of a shared package (packages/*): plain TypeScript, Node
 * scripts, no app imports, the bans of its runtime. `owns` names the
 * restricted globals the package owns (packages/client owns fetch).
 */
export function packageConfigs(
  tsconfigRootDir: string,
  runtime: PackageRuntime,
  owns: readonly RestrictedGlobal[] = [],
): Linter.Config[] {
  const hermes = runtime !== "node";
  return [
    globalIgnores([
      "dist/**",
      "third_party/**",
      "coverage/**",
      // A package's git-ignored Python venv (scripts/setup-dev.sh creates
      // packages/computer-use/.venv; the pip pyright in it ships JavaScript).
      "**/.venv/**",
      ...generatedIn(relative(import.meta.dirname, tsconfigRootDir)),
    ]),
    ...baseConfigs,
    ...typeScriptConfigs({ projectService: true, tsconfigRootDir }),
    {
      name: "packages/node-scripts",
      files: JS_FILES,
      languageOptions: { globals: globals.node },
    },
    ...architectureRules([APP_PACKAGES.webapp, APP_PACKAGES.mobile]),
    {
      name: `packages/runtime-${runtime}`,
      ignores: TEST_FILES,
      rules: {
        ...restrictedGlobals(owns, RUNTIME_GLOBALS[runtime]),
        ...(hermes ? restrictedSyntax({ extra: HERMES_SYNTAX_SELECTORS }) : {}),
      },
    },
    testRules,
    formattingOff,
  ];
}
