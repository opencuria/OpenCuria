import { Linter } from 'eslint'
import pluginVue from 'eslint-plugin-vue'
import { describe, expect, it } from 'vitest'

import { VUE_TEMPLATE_BANS, typeScriptConfigs } from '../../../eslint.shared'

/**
 * The template bans of eslint.shared.ts (VUE_TEMPLATE_BANS, the `.vue` block
 * of eslint.config.ts): typescript-eslint never sees a template, so
 * `vue/no-restricted-syntax` bans its type-checker escapes there and
 * `vue/no-console` its console calls. A narrowing `as` stays allowed.
 */
/** The TypeScript parser of the shared presets (typescript-eslint's). */
function typeScriptParser(): Linter.Parser {
  const parser = typeScriptConfigs({})
    .map(({ languageOptions }) => languageOptions?.['parser'])
    .find(
      (value): value is Linter.Parser =>
        typeof value === 'object' && value !== null && 'parseForESLint' in value,
    )
  if (parser === undefined) throw new Error('The shared presets set no TypeScript parser')
  return parser
}

const SCRIPT = `<script setup lang="ts">
defineProps<{ title: string; description?: string }>()
</script>
`

/** The template rules' reports for a template body, as `line: rule` entries. */
function reports(template: string): string[] {
  const linter = new Linter({ configType: 'flat' })
  const messages = linter.verify(
    `${SCRIPT}<template>\n${template}\n</template>\n`,
    [
      ...pluginVue.configs['flat/base'],
      {
        files: ['**/*.vue'],
        languageOptions: { parserOptions: { parser: typeScriptParser(), sourceType: 'module' } },
        rules: VUE_TEMPLATE_BANS,
      },
    ],
    'src/components/Probe.vue',
  )
  // A template that does not parse would report nothing.
  expect(messages.filter(({ fatal }) => fatal)).toEqual([])
  return messages.map(({ ruleId, message }) => `${String(ruleId)}: ${message.split(':')[0] ?? ''}`)
}

const SYNTAX = 'vue/no-restricted-syntax'

describe('VUE_TEMPLATE_BANS', () => {
  it.each([
    [
      'as unknown as',
      '<p>{{ (title as unknown as number) + 1 }}</p>',
      `${SYNTAX}: No \`as unknown as T\``,
    ],
    ['as never', '<p :title="description as never">x</p>', `${SYNTAX}: No \`as never\``],
    [
      'as never[]',
      '<p v-for="item in (title as never[])" :key="item">x</p>',
      `${SYNTAX}: No \`as never\``,
    ],
    [
      'as any',
      '<p>{{ (title as any).probe }}</p>',
      `${SYNTAX}: No \`any\` in a template (no-explicit-any cannot see it)`,
    ],
    [
      'a non-null assertion',
      '<p>{{ description!.length }}</p>',
      `${SYNTAX}: No non-null assertion in a template (no-non-null-assertion cannot see it)`,
    ],
    [
      'an angle-bracket assertion',
      '<p :title="<string>description">x</p>',
      `${SYNTAX}: No \`<T>value\` assertion in a template`,
    ],
    [
      'a type argument',
      '<p>{{ Array.of<string>(title) }}</p>',
      `${SYNTAX}: No type arguments in a template (ESLint cannot read them)`,
    ],
    [
      'a typed handler parameter',
      '<button type="button" @click="(event: MouseEvent) => event">x</button>',
      `${SYNTAX}: No type annotation on a template binding (ESLint cannot read it)`,
    ],
    [
      'a console call',
      '<button type="button" @click="console.info(title)">x</button>',
      'vue/no-console: Unexpected console statement.',
    ],
  ])('bans %s', (_name, template, report) => {
    expect(reports(template)).toContain(report)
  })

  it('allows a narrowing `as` and plain expressions', () => {
    expect(
      reports('<p :title="title">{{ (description as string).length }} {{ title }}</p>'),
    ).toEqual([])
  })
})
