import { vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import HarnessChatInput from './HarnessChatInput.vue'
import ComposerRichEditor from './ComposerRichEditor.vue'
import * as harnessApi from '@/services/harness.api'
import type { HarnessEngine, ProviderModel } from '@opencuria/chat-core/harnessModels'
import { resetProviderCatalogCache } from '@/services/providerCatalog'
import { resetRecentModelsCache } from '@/services/recentModels'
import { invalidateAgentConfigs } from '@/services/agentConfigs'
import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import { FakeIntersectionObserver } from '@/components/observers.fixtures'
import { nth, present } from '@/components/queries.fixtures'
import type { ComposerDraft } from './composerDraft'

/*
 * Shared setup for the HarnessChatInput tests. Every test file mocks
 * `@/services/harness.api` (listEngineModels, listHarnessEngines,
 * listAgentConfigs, listRecentModels, saveRecentModel), `@/services/workspaceFiles`
 * and `vue-sonner` itself, because vi.mock is hoisted per file.
 */

export const nativeModelsMock = vi.fn<() => Promise<ProviderModel[]>>()
const claudeModelsMock = vi.fn<() => Promise<ProviderModel[]>>()
export const codexModelsMock = vi.fn<() => Promise<ProviderModel[]>>()
export const listHarnessEnginesMock = vi.mocked(harnessApi.listHarnessEngines)
export const listAgentConfigsMock = vi.mocked(harnessApi.listAgentConfigs)

const nativeEngine: HarnessEngine = {
  id: 'native',
  name: 'OpenCuria',
  modes: ['build', 'plan'],
  connected: true,
  default_model: null,
  default_effort: null,
}
const claudeEngine: HarnessEngine = {
  id: 'claude',
  name: 'Claude Agent',
  modes: ['build', 'plan'],
  connected: true,
  default_model: 'sonnet',
  default_effort: 'high',
}

const catalog: ProviderModel[] = [
  {
    id: 'openrouter/model-big',
    name: 'Big',
    provider: 'openrouter',
    reasoning_efforts: ['low', 'high'],
    default_effort: 'high',
    supports_tools: true,
    context_length: 200_000,
    max_output_tokens: 32_768,
  },
  {
    id: 'openrouter/model-small',
    name: 'Small',
    provider: 'openrouter',
    reasoning_efforts: [],
    default_effort: '',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
  },
]

const dropdownStubs = {
  ...dropdownMenuStubs,
  DropdownMenuItem: { template: '<button type="button"><slot /></button>' },
}

export function mountInput(props: Record<string, unknown> = {}, attachTo?: Element) {
  return mount(HarnessChatInput, {
    props: { workspaceId: 'ws-1', ...props },
    ...(attachTo ? { attachTo } : {}),
    global: { stubs: dropdownStubs },
  })
}

/** Drive the contenteditable exactly as a plain-text browser input. */
export async function setEditorText(wrapper: VueWrapper, text: string): Promise<void> {
  const selector = wrapper.find('[data-testid="composer-textarea"]').exists()
    ? '[data-testid="composer-textarea"]'
    : '[data-testid="task-prompt"]'
  const el = wrapper.get(selector).element as HTMLElement
  el.textContent = text
  const range = document.createRange()
  range.selectNodeContents(el)
  range.collapse(false)
  const selection = present(window.getSelection())
  selection.removeAllRanges()
  selection.addRange(range)
  await wrapper.get(selector).trigger('input')
}
export function editorText(wrapper: VueWrapper): string {
  return (wrapper.findComponent(ComposerRichEditor).vm as unknown as { value(): string }).value()
}
export function editorCursor(wrapper: VueWrapper, offset: number): void {
  const editor = wrapper.findComponent(ComposerRichEditor).vm as unknown as {
    setCursor(offset: number): void
  }
  editor.setCursor(offset)
}

export const codexModels: ProviderModel[] = [
  {
    ...nth(catalog, 0),
    id: 'chatgpt/gpt-6.1-sol',
    provider: 'chatgpt',
    name: 'Codex Sol',
    reasoning_efforts: ['low', 'medium', 'high', 'ultra'],
    default_effort: 'high',
  },
  { ...nth(catalog, 0), id: 'openrouter/vendor/codex', name: 'Router Codex' },
]

export function enableCodex(defaultModel = 'chatgpt/gpt-6.1-sol'): void {
  listHarnessEnginesMock.mockResolvedValue([
    nativeEngine,
    claudeEngine,
    {
      id: 'codex',
      name: 'Codex',
      modes: ['build', 'plan'],
      connected: true,
      default_model: defaultModel,
      default_effort: 'high',
    },
  ])
  codexModelsMock.mockResolvedValue(codexModels)
}

/** Fresh Pinia, caches and API mocks: native + Claude engines, two agent defaults. */
export function setupComposer(): void {
  if (typeof IntersectionObserver === 'undefined') {
    vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
  }
  setActivePinia(createPinia())
  vi.clearAllMocks()
  resetProviderCatalogCache()
  invalidateAgentConfigs()
  resetRecentModelsCache()
  vi.mocked(harnessApi.listRecentModels).mockResolvedValue([])
  listAgentConfigsMock.mockResolvedValue([
    {
      agent: 'build',
      mode: 'primary',
      description: '',
      model: 'openrouter/model-big',
      effort: 'high',
      inherit_model: false,
      effort_strategy: 'fixed',
    },
    {
      agent: 'plan',
      mode: 'primary',
      description: '',
      model: 'openrouter/model-small',
      effort: '',
      inherit_model: false,
      effort_strategy: 'fixed',
    },
  ])
  vi.mocked(harnessApi.listEngineModels).mockImplementation((engine) => {
    if (engine === 'native') return nativeModelsMock()
    if (engine === 'claude') return claudeModelsMock()
    return codexModelsMock()
  })
  nativeModelsMock.mockResolvedValue(catalog)
  listHarnessEnginesMock.mockResolvedValue([nativeEngine, claudeEngine])
  claudeModelsMock.mockResolvedValue([
    {
      id: 'sonnet',
      name: 'Claude Sonnet',
      provider: 'claude',
      reasoning_efforts: ['high'],
      default_effort: 'high',
      supports_tools: true,
      context_length: 200_000,
      max_output_tokens: 16_000,
    },
  ])
}

/** The drafts the composer emitted with `send`, oldest first. */
export function sentDrafts(wrapper: VueWrapper): ComposerDraft[] {
  return (wrapper.emitted<[ComposerDraft]>('send') ?? []).map(([draft]) => draft)
}
