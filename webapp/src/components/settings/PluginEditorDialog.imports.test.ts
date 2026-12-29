import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'

import {
  created,
  makePlugin,
  mountEditor,
  resetEditorMocks,
  save,
  updated,
} from './PluginEditorDialog.fixtures'
import type { PluginImport } from '@opencuria/chat-core/plugins'

vi.mock(
  'vue-sonner',
  async () => (await import('@/components/chat/composerModules.fixtures')).sonnerModule,
)
vi.mock('@/stores/plugins', () => import('./PluginEditorDialog.stores.fixtures'))
vi.mock('@/stores/auth', () => import('./PluginEditorDialog.stores.fixtures'))
vi.mock('@/stores/credentials', () => import('./PluginEditorDialog.stores.fixtures'))

beforeEach(resetEditorMocks)

const ImportStub = {
  name: 'PluginSourceImport',
  props: ['kind'],
  emits: ['skills', 'plugin', 'cancel'],
  template: '<div :data-testid="`source-stub-${kind}`" />',
}

const claudePlugin: PluginImport = {
  name: 'Notes',
  description: 'Notes everywhere.',
  category: 'productivity',
  website_url: 'https://notes.example',
  repository_url: 'https://github.com/acme/notes',
  skills: [
    {
      name: 'notes',
      description: 'Take notes.',
      body: 'Write them down.',
      license: 'MIT',
      compatibility: '',
      metadata: {},
      allowed_tools: '',
      source_url: 'https://github.com/acme/notes/tree/c/skills/notes',
      files: [{ path: 'scripts/run.sh', sha256: 'a'.repeat(64), size: 3, executable: true }],
    },
  ],
  mcp_config: {
    mcpServers: { notes: { type: 'http', url: 'https://mcp.notes.example/{{setting.ws}}' } },
  },
  settings: [
    {
      key: 'ws',
      label: 'Workspace',
      description: '',
      type: 'text',
      required: true,
      default: '',
      options: [],
    },
  ],
  setup_script_linux: 'echo setup',
  notices: ['Hooks are not imported'],
}

describe('PluginEditorDialog imports', () => {
  it('fills a new plugin from a Claude Code plugin with skills, settings and setup', async () => {
    const wrapper = mountEditor(null, { PluginSourceImport: ImportStub })
    await wrapper.get('[data-testid="plugin-import-claude"]').trigger('click')
    wrapper.getComponent(ImportStub).vm.$emit('plugin', claudePlugin)
    await flushPromises()

    expect(wrapper.get('[data-testid="plugin-import-notices"]').text()).toBe(
      'Hooks are not imported',
    )
    expect(wrapper.find('[data-testid="plugin-setup-editor"]').exists()).toBe(true)
    await save(wrapper)
    expect(created()).toMatchObject({
      name: 'Notes',
      description: 'Notes everywhere.',
      category: 'productivity',
      website_url: 'https://notes.example',
      repository_url: 'https://github.com/acme/notes',
      setup_script_linux: 'echo setup',
      settings: [{ key: 'ws', label: 'Workspace', type: 'text', required: true }],
      skills: [
        {
          name: 'notes',
          license: 'MIT',
          source_url: 'https://github.com/acme/notes/tree/c/skills/notes',
          files: [{ path: 'scripts/run.sh', sha256: 'a'.repeat(64), executable: true }],
        },
      ],
      mcp_servers: [
        { transport: 'streamable_http', url: 'https://mcp.notes.example/{{setting.ws}}' },
      ],
    })
  })

  it('keeps the category, settings and setup of an existing plugin on save', async () => {
    const plugin = makePlugin({
      category: 'documents',
      has_setup: true,
      setup_script_linux: 'echo keep\n',
      setup_timeout_seconds: 600,
      settings: [
        {
          key: 'region',
          label: 'Region',
          description: '',
          type: 'select',
          required: false,
          default: 'eu',
          options: ['eu', 'us'],
        },
      ],
    })
    const wrapper = mountEditor(plugin)
    await flushPromises()
    await save(wrapper)

    expect(updated()).toMatchObject({
      category: 'documents',
      setup_script_linux: 'echo keep\n',
      setup_timeout_seconds: 600,
      settings: [{ key: 'region', type: 'select', default: 'eu', options: ['eu', 'us'] }],
    })
  })

  it('refuses a setting placeholder no setting defines', async () => {
    const wrapper = mountEditor(null, { PluginSourceImport: ImportStub })
    await wrapper.get('[data-testid="plugin-name"]').setValue('Broken')
    await wrapper.get('[data-testid="plugin-import-claude"]').trigger('click')
    wrapper.getComponent(ImportStub).vm.$emit('plugin', { ...claudePlugin, settings: [] })
    await flushPromises()
    await save(wrapper)

    expect(wrapper.get('[data-testid="plugin-editor-validation"]').text()).toContain(
      '{{setting.ws}} is used but no setting has that key.',
    )
  })
})
