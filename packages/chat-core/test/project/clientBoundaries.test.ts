import { describe, expect, it } from "vitest";
import { aliasesOf, coreAliases } from "./clientAliases.fixtures";
import {
  CLIENTS,
  GROUPS,
  clientFindings,
  copiedFunctions,
  definedFunctions,
  isSource,
  sharedFunctions,
} from "./clientBoundaries.fixtures";

/**
 * Architecture boundaries between chat-core and its clients that ESLint and
 * dependency-cruiser cannot express.
 *
 * Rules shared by the web and native clients have exactly one
 * implementation in chat-core. Clients import them; a client function,
 * method or name given a function value (a variable, property, default,
 * JSX attribute or assignment; a hook's function such as `useCallback(fn)`)
 * named like a chat-core export is a second copy of that rule.
 *
 * Clients import chat-core from its own module paths. ESLint bans every
 * re-export statement, export list, `export default name` and destructured
 * export of an object; an exported alias (`export const name = coreName`,
 * `= core.name` of a namespace import, an object, array or class that holds
 * them, a member of such a literal, a module-level alias of them, or an
 * exported binding they are assigned to: `name = coreName`,
 * `name.member = coreName`, `[name] = [coreName]`, a pattern default) would
 * still hide the owner behind a client-local path, so this test bans those
 * too, and the ESLint-banned forms in case that ban moves. A call's result
 * is the callee's value, not an alias (`makeApi(coreName)`,
 * `Object.assign(name, { coreName })`).
 *
 * The sources are read with the TypeScript parser
 * (clientBoundaries.fixtures.ts, clientAliases.fixtures.ts), so layout,
 * comments and names do not matter.
 *
 * Browser globals, Hermes syntax and framework imports in chat-core are
 * ESLint (`packageConfigs` runtime "logic") and dependency-cruiser rules.
 */
function aliases(source: string): string[] {
  return coreAliases("module.ts", source);
}

describe("client boundaries", () => {
  it("reads chat-core's functions and every client function form", () => {
    expect(sharedFunctions()).toContain("setMcpKind");
    expect(
      definedFunctions(
        "module.ts",
        "export const run: (value: string) => string = (value) => value\n" +
          "const other = async (count: number) => count\n" +
          "export const wrapped: (\n  value: string,\n) => string =\n" +
          "  (value) => value;\n" +
          "const generic = <T,>(value: T): T => value\n" +
          "export const named = function (value: string) {}\n" +
          "export function* steps() {}\n",
      ),
    ).toEqual(["run", "other", "wrapped", "generic", "named", "steps"]);
    expect(
      definedFunctions(
        "module.ts",
        "const rows = {\n  format(ms: number): string {\n    return String(ms);\n  },\n" +
          "  arrow: (ms: number) => ms,\n  'quoted': function () {},\n" +
          "  ['computed']() {},\n  value: 1,\n};\n" +
          "class Rows {\n  method(): void {}\n  static field = (ms: number) => ms;\n" +
          "  #own = function () {};\n  get total(): number {\n    return 1;\n  }\n}\n" +
          "const commented = /* rows */ (ms: number) => ms;\n" +
          "const $dollar = ((ms: number) => ms) as (ms: number) => number;\n" +
          "const made = makeFormatter();\n" +
          "const handler = function inner() {};\n",
      ),
    ).toEqual([
      "format",
      "arrow",
      "quoted",
      "computed",
      "method",
      "field",
      "own",
      "commented",
      "$dollar",
      "handler",
      "inner",
    ]);
    expect(
      definedFunctions(
        "Panel.vue",
        '<template>\n  <p @click="() => run()">{{ mode() }}</p>\n</template>\n\n' +
          '<script lang="ts">\nexport const mode = () => "x";\n</script>\n\n' +
          '<script setup lang="ts">\nfunction run(): void {}\n</script>\n',
      ),
    ).toEqual(["mode", "run"]);
  });

  it("reads functions held by hooks, defaults, JSX, assignments and literals", () => {
    expect(
      definedFunctions(
        "Row.tsx",
        "function Row({ format = (ms: number) => ms }: Props, other = () => 1) {\n" +
          "  const a = useCallback((ms: number): string => String(ms), []);\n" +
          "  const b = React.useCallback(function (ms: number) {\n    return ms;\n  }, []);\n" +
          "  const c = useMemo(() => (ms: number) => ms, []);\n" +
          "  const d = useMemo(() => {\n    return (ms: number) => ms;\n  }, []);\n" +
          "  const e = useEffectEvent(() => {});\n" +
          "  const m = useRef((ms: number) => ms);\n" +
          "  const n = computed(() => (ms: number) => ms);\n" +
          "  const o = shallowRef(function () {});\n" +
          "  const p = useLatestHandler((ms: number) => ms, '');\n" +
          "  const q = useDebounceFn(() => {}, 100);\n" +
          "  rows.f = (ms: number) => ms;\n  rows['g'] ??= () => 1;\n" +
          "  const [h] = [(ms: number) => ms];\n" +
          "  const { k: i } = { k: (ms: number) => ms };\n" +
          "  const j = { l: (ms: number) => ms }.l;\n" +
          "  return <List render={(ms: number) => ms} />;\n}\n",
      ),
    ).toEqual([
      "Row",
      "format",
      "other",
      "a",
      "b",
      "c",
      "d",
      "e",
      "m",
      "n",
      "o",
      "p",
      "q",
      "f",
      "g",
      "h",
      "i",
      "k",
      "j",
      "l",
      "render",
    ]);
    expect(
      definedFunctions(
        "Rows.tsx",
        "const rows = useMemo(() => [1], []);\n" +
          "const last = computed(() => items.at(-1));\n" +
          "const count = ref(0);\n" +
          "const timer = useRef<number | null>(null);\n" +
          "const run = useCallback(handler, []);\n" +
          "const made = useMemo(() => makeFormatter(), []);\n" +
          "const wrapped = makeFormatter((ms: number) => ms);\n" +
          "const [state] = useState(() => 1);\n" +
          "const counted = { m: 1 }.m;\n" +
          "const [n] = [...more];\n" +
          "rows.o = handler;\n" +
          "const view = <List count={1} />;\n",
      ),
    ).toEqual([]);
  });

  it("reads every client source", () => {
    expect(GROUPS).toEqual(
      expect.arrayContaining([
        "webapp/src/components/chat/",
        "mobile/src/ui/",
        "mobile/src/settings/pages/",
        "packages/client/src/",
      ]),
    );
    expect(CLIENTS.map((source) => source.path)).toEqual(
      expect.arrayContaining([
        "webapp/src/App.vue",
        "mobile/src/components/messages/MessageRow.tsx",
        "mobile/app/index.tsx",
        "mobile/index.ts",
        "packages/client/src/api.ts",
      ]),
    );
    const paths = ["a.ts", "b.tsx", "c.mts", "d.cts", "e.vue", "f.d.ts"];
    expect(paths.filter(isSource)).toEqual(paths);
    expect(
      [
        "a.test.ts",
        "b.test.tsx",
        "c.test.mts",
        "d.js",
        "node_modules/e.ts",
      ].filter(isSource),
    ).toEqual([]);
  });

  it.each(GROUPS)(
    "leaves every chat-core function to chat-core: %s",
    (group) => {
      expect(clientFindings(group, copiedFunctions)).toEqual([]);
    },
  );

  it("lets clients import chat-core directly instead of aliasing it", () => {
    expect(
      aliases("import { a } from '@opencuria/chat-core/x'\nexport const b = a"),
    ).toEqual(["a as b"]);
    expect(
      aliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "export const b: typeof a = a\nexport type U = T\n",
      ),
    ).toEqual(["a as b", "T as U"]);
    expect(
      aliases("import { a } from '@opencuria/chat-core/x'\nexport default a\n"),
    ).toEqual(["a as default"]);
    expect(
      aliases(
        "import * as core from '@opencuria/chat-core/x'\n" +
          "export const b = core.a\nexport type U = core.T\nexport default core.c;\n",
      ),
    ).toEqual(["core as b", "core as U", "core as default"]);
    expect(
      aliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "export const aLongNameForTheAlias: typeof a =\n  a;\n" +
          "export const b: (\n  value: number,\n) => string = a;\n" +
          "export type ALongNameForTheTypeAlias =\n  T;\n" +
          "export const c = a satisfies (value: number) => string;\n" +
          "export const d = a!\n",
      ),
    ).toEqual([
      "a as aLongNameForTheAlias",
      "a as b",
      "T as ALongNameForTheTypeAlias",
      "a as c",
      "a as d",
    ]);
    expect(
      aliases(
        "import * as core from '@opencuria/chat-core/x'\n" +
          "export const { a } = core\n" +
          "export const {\n  b: renamed,\n  c,\n} = core;\n" +
          "export const [first] = core.pairs\n",
      ),
    ).toEqual(["core as a", "core as renamed", "core as c", "core as first"]);
  });

  it("reads every layout and value form of an alias", () => {
    expect(
      aliases(
        "import { a, b } from '@opencuria/chat-core/x'\n" +
          "import * as $core from '@opencuria/chat-core/y'\n" +
          "export const c = a; // the rows' formatter\n" +
          "export const d = a,\n  e = b;\n" +
          "export const f = /* rows */ a;\n" +
          "export const $g = a;\n" +
          "export const h = $core.a;\n" +
          "export const i: {\n  run: typeof a;\n\n  count: number;\n} = { run: a, count: 1 };\n" +
          "export const { j } = { ...$core };\n" +
          "export const [k] = [$core.a];\n" +
          "export const { l } = { l: b };\n",
      ),
    ).toEqual([
      "a as c",
      "a as d",
      "b as e",
      "a as f",
      "a as $g",
      "$core as h",
      "a as i",
      "$core as j",
      "$core as k",
      "b as l",
    ]);
    expect(
      aliases(
        "import { a, type T } from '@opencuria/chat-core/x'\n" +
          "const local = a;\nconst table = { format: local };\n" +
          "export const m = table.format;\n" +
          "export const n = ready ? a : fallback;\n" +
          "export const o = (0, a);\n" +
          "export const p = (a as typeof a)!;\n" +
          "export const q = [...[a]];\n" +
          "export class R {\n  static format = a;\n}\n" +
          "export { local as s };\n" +
          "export { t } from '@opencuria/chat-core/z';\n" +
          "export * from '@opencuria/chat-core/z';\n" +
          "export * as u from '@opencuria/chat-core/z';\n" +
          "export const v = await import('@opencuria/chat-core/z');\n" +
          "export type W = (T);\n" +
          "export namespace N {\n  export const x = a;\n}\n",
      ),
    ).toEqual([
      "a as m",
      "a as n",
      "a as o",
      "a as p",
      "a as q",
      "a as R",
      "a as s",
      "t as t",
      "@opencuria/chat-core/z as *",
      "@opencuria/chat-core/z as u",
      "@opencuria/chat-core/z as v",
      "T as W",
      "a as N.x",
    ]);
    expect(
      coreAliases(
        "Panel.vue",
        '<script setup lang="ts">\nimport { a } from "@opencuria/chat-core/x";\n</script>\n\n' +
          '<script lang="ts">\nexport const b = a;\n</script>\n',
      ),
    ).toEqual(["a as b"]);
  });

  it("reads an alias through a member of a literal", () => {
    expect(
      aliases(
        "import { a, b } from '@opencuria/chat-core/x'\n" +
          "export const c = { format: a }.format;\n" +
          "export const d = [a][0];\n" +
          "export const e = { format: a, label: 'rows' }['format'];\n" +
          "export const f = { ...{ format: b } }.format;\n" +
          "export const g = (ready ? { run: a } : { run: b }).run;\n" +
          "export const h = { format: a, count: 1 }.count;\n" +
          "export const i = {\n  run(value: number) {\n    return a(value);\n  },\n}.run;\n",
      ),
    ).toEqual(["a as c", "a as d", "a as e", "b as f", "a as g", "b as g"]);
  });

  it("reads an alias assigned to an exported variable", () => {
    expect(
      aliases(
        "import { a } from '@opencuria/chat-core/x'\n" +
          "export let b = String;\nb = a;\n" +
          "export let c: typeof a | undefined;\n" +
          "export function init(): void {\n  c ??= a;\n}\n" +
          "export let d = 1;\nd = 2;\n",
      ),
    ).toEqual(["a as b", "a as c"]);
  });

  it("reads an alias assigned to a member or through a pattern", () => {
    expect(
      aliases(
        "import { a, b } from '@opencuria/chat-core/x'\n" +
          "export const c: { f: typeof a } = { f: String };\nc.f = a;\n" +
          "export const d = { f: String };\nd['f'] = b;\n" +
          "export class E {}\nE.f = a;\n" +
          "export function g() {}\ng.f = b;\n" +
          "export let h = String;\n[h] = [a];\n" +
          "export let i = String;\n({ f: i } = { f: b });\n" +
          "export let j = String;\n({ j = a } = {});\n" +
          "export let k = String;\n[k = b] = [];\n" +
          "export const { l = a } = make();\n" +
          "export const [m = b] = make();\n" +
          "export const n = { count: 0 };\nn.count = 1;\n" +
          "export const o = {};\nObject.assign(o, { f: a });\n",
      ),
    ).toEqual([
      "a as c",
      "b as d",
      "a as E",
      "b as g",
      "a as h",
      "b as i",
      "a as j",
      "b as k",
      "a as l",
      "b as m",
    ]);
  });

  it("leaves calls, code and local names alone", () => {
    expect(
      aliases(
        "import { a, makeApi, type T } from '@opencuria/chat-core/x'\n" +
          "export const { list } = makeApi(a)\n" +
          "export const b: T =\n  a(1);\n" +
          "export type U = T<string>\n" +
          "declare module 'm' {\n  export const c: T\n}\n\nconst d = a\n" +
          "export const e = (value: number) => a(value);\n" +
          "export function f() {\n  return a;\n}\n" +
          "export const g = {\n  run(value: number) {\n    return a(value);\n  },\n};\n" +
          "export const h = new Map([[1, a]]);\n" +
          "export const i = { ...other, count: 1 };\n",
      ),
    ).toEqual([]);
  });

  it.each(GROUPS)("imports chat-core directly, never an alias: %s", (group) => {
    expect(clientFindings(group, aliasesOf)).toEqual([]);
  });
});
