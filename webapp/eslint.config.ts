import { globalIgnores } from 'eslint/config'
import {
  configureVueProject,
  defineConfigWithVueTs,
  vueTsConfigs,
} from '@vue/eslint-config-typescript'
import pluginVue from 'eslint-plugin-vue'
import {
  APP_PACKAGES,
  NO_UNSAFE_RULES,
  TEST_FILES,
  TYPE_SCRIPT_PRESETS,
  TYPE_SCRIPT_RULES,
  VUE_BUDGETS,
  VUE_TEMPLATE_BANS,
  architectureRules,
  baseConfigs,
  formattingOff,
  restrictedGlobals,
  restrictedImports,
  restrictedSyntax,
  testRules,
} from '../eslint.shared'

// `allowComponentTypeUnsafety` keeps its default (true): typescript-eslint cannot
// read the types of `.vue` modules, so its `no-unsafe-*` rules would flag every
// imported component as an error-typed value. vue-tsc type-checks component use
// under the strictest tsconfig instead. Plain production modules turn the rules
// on again (app/typed-modules): `.vue` files and tests keep the allowance.
configureVueProject({
  tsSyntaxInTemplates: true,
  scriptLangs: ['ts'],
  rootDir: import.meta.dirname,
})

export default [
  ...defineConfigWithVueTs(
    {
      name: 'app/files-to-lint',
      files: ['**/*.{vue,ts,mts,tsx}'],
    },

    globalIgnores(['**/dist/**', '**/dist-ssr/**', '**/coverage/**']),

    ...baseConfigs,
    ...pluginVue.configs['flat/recommended'],
    ...TYPE_SCRIPT_PRESETS.map((name) => vueTsConfigs[name]),

    {
      name: 'app/typescript',
      files: ['**/*.{ts,mts,tsx,vue}'],
      languageOptions: { parserOptions: { tsconfigRootDir: import.meta.dirname } },
      rules: TYPE_SCRIPT_RULES,
    },

    ...architectureRules([APP_PACKAGES.mobile]),

    {
      name: 'app/vue',
      files: ['**/*.vue'],
      rules: { ...VUE_BUDGETS, ...VUE_TEMPLATE_BANS, 'vue/no-v-html': 'error' },
    },

    {
      // shadcn-vue library folders: upstream single-word names and index re-exports.
      name: 'app/ui-library',
      files: ['src/components/ui/**'],
      rules: {
        ...restrictedSyntax({ allowReExports: true }),
        'vue/multi-word-component-names': 'off',
      },
    },

    {
      // The single owner of localStorage/sessionStorage: typed keys, one API.
      name: 'app/browser-storage-owner',
      files: ['src/lib/browserStorage.ts'],
      rules: restrictedGlobals(['localStorage', 'sessionStorage']),
    },

    {
      // The single owner of async components: a failed load shows instead of nothing.
      name: 'app/lazy-component-owner',
      files: ['src/components/common/lazyComponent.ts'],
      rules: restrictedImports([APP_PACKAGES.mobile], { allowAsyncComponents: true }),
    },

    {
      // The markdown renderer sanitizes with DOMPurify before it binds HTML.
      name: 'app/markdown-renderer-owner',
      files: ['src/components/chat/HarnessMarkdown.vue'],
      rules: { 'vue/no-v-html': 'off' },
    },

    testRules,
    formattingOff,
  ),
  // After the Vue TypeScript presets, which turn the rules off for every file.
  {
    name: 'app/typed-modules',
    files: ['src/**/*.{ts,mts,tsx}'],
    ignores: TEST_FILES,
    rules: NO_UNSAFE_RULES,
  },
  {
    // The entry point hands App.vue to createApp; typescript-eslint cannot read
    // the type of a single-file component, vue-tsc checks the call.
    name: 'app/entry-point',
    files: ['src/main.ts'],
    rules: { '@typescript-eslint/no-unsafe-argument': 'off' },
  },
]
