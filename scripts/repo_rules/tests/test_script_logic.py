import pytest

from repo_rules.script_logic import blank_literals, has_logic, script_branches


@pytest.mark.parametrize(
    "source",
    [
        "export function add(a: number, b: number) {\n  return a + b;\n}\n",
        "export const isOpen = (state: State) => state.open && !state.busy;\n",
        "export const run = async () => {\n  await save();\n};\n",
        "class Store {\n  load(id: string): void {\n    this.id = id;\n  }\n}\n",
        "export const api = {\n  list() {\n    return client.get('/x')\n  },\n}\n",
        "export function Badge() {\n  return <Text>Don't</Text>;\n}\n",
        "export default defineStore('x', () => {\n  const a = ref(1)\n  return { a }\n})\n",
        "const pattern = /['\"]/g;\nexport const strip = (v: string) => v.replace(pattern, '');\n",
    ],
)
def test_modules_with_functions_hold_logic(source):
    assert has_logic("module.ts", source)


@pytest.mark.parametrize(
    "source",
    [
        "export type Mode = 'a' | 'b';\nexport interface Props {\n  onPress: () => void;\n}\n",
        "export type Handler =\n  | ((event: Event) => void)\n  | null\n",
        "type Fn<T> = T extends string\n  ? (value: T) => Promise<void>\n  : never;\n",
        "export const LIMITS = { files: 10, bytes: 1024 } as const;\n",
        "export const { list: getList } = createApi(getClient)\n",
        "declare module 'x' {\n  export function f(): void;\n}\n",
        "export const noop = () => {};\nexport const empty = () => null;\n",
        "// function looksLikeCode() { return 1 }\nexport const NAME = 'x => y';\n",
        "export const Action: (props: { a: string }) => null = () =>\n  null;\n",
        "export interface Meter {\n  subscribe(listener: () => void): () => void;\n}\n",
    ],
)
def test_types_constants_and_trivial_functions_hold_no_logic(source):
    assert not has_logic("module.ts", source)


@pytest.mark.parametrize(
    "source",
    [
        "export function f(a: boolean) {\n  if (a) return 1;\n  return 2;\n}\n",
        "export const tone = (busy: boolean) => (busy ? 'a' : 'b');\n",
        "export const label = (name?: string) => name ?? 'App';\n",
        "export const shown = (a: boolean, b: boolean) => a && b;\n",
        "export const deep = (item?: { name: string }) => item?.name;\n",
        "export const names = (items: Item[]) => items.map((item) => item.name);\n",
        "export function last(items: number[]) {\n  for (const x of items) use(x);\n}\n",
        "export const width = (w: number) => Math.min(Math.max(w, 10), 99);\n",
        "export const tone = (kind: Kind) => TONES[kind];\n",
        "export const pick = (theme: Theme, at: number) => theme.ramps()[at];\n",
    ],
)
def test_conditions_loops_iteration_clamps_and_lookups_branch(source):
    assert script_branches(source)


@pytest.mark.parametrize(
    "source",
    [
        "export function colors(theme: Theme) {\n  return { ink: theme.text };\n}\n",
        (
            "export function Mark({ size = 32 }: { size?: number }) {\n"
            "  return <Svg width={size} />;\n}\n"
        ),
        "export type Pick = A extends B ? C : D;\nexport const x = () => ({ a: 1 });\n",
        "// if (a) b();\nexport const text = 'a ? b : c && d';\n",
        (
            "export const first = (items: number[]) => items[0];\n"
            "export const ink = (theme: Theme) => theme['text'];\n"
            "export const keyed = (key: string) => ({ [key]: 1 });\n"
            "export const [a, b] = PAIR;\n"
        ),
    ],
)
def test_values_defaults_types_and_literals_do_not_branch(source):
    assert not script_branches(source)


def test_blanking_keeps_line_breaks_and_empties_literals():
    source = "const a = 'x\\'y'; // note\n/* block\ncomment */ const b = `t${c}`;\n"

    assert blank_literals(source) == "const a = ''; \n\n const b = ``;\n"


def test_an_open_quote_in_jsx_text_ends_at_the_line_break():
    source = "<Text>Don't</Text>\nexport function f() {\n  return 1;\n}\n"

    assert "function f()" in blank_literals(source)


def test_a_vue_component_with_script_logic_holds_logic():
    source = (
        '<script setup lang="ts">\nconst open = () => emit("open")\n</script>\n'
        "<template><button>Open</button></template>\n"
    )

    assert has_logic("Open.vue", source)


@pytest.mark.parametrize(
    "template",
    [
        '<div v-if="open">x</div>',
        '<li v-for="item in items">{{ item }}</li>',
        '<input v-model.number="value" />',
        '<button @click.stop="close">x</button>',
    ],
)
def test_a_vue_template_that_branches_or_handles_events_holds_logic(template):
    source = f"<template>\n  {template}\n</template>\n"

    assert has_logic("Part.vue", source)


def test_a_vue_component_that_only_shows_props_holds_no_logic():
    source = (
        '<script setup lang="ts">\ndefineProps<{ label: string }>()\n</script>\n'
        '<template><span :title="label">{{ label }}</span></template>\n'
    )

    assert not has_logic("Label.vue", source)
