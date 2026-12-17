import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'
import HarnessChatInput from './HarnessChatInput.vue'
import { useMentionMirror } from '@/composables/composer/useComposerHost'
import type { FileNode } from '@/types'
import { editorText, setEditorText, setupComposer } from './HarnessChatInput.fixtures'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

vi.mock('vue-sonner', async () => (await import('./composerModules.fixtures')).sonnerModule)

vi.mock('@/services/harness.api', async () =>
  (await import('./composerModules.fixtures')).harnessApiModule(),
)

/** Store-owned lists: hosts hand the same arrays to every render. */
const skills: SelectableSkill[] = [
  {
    id: 'skill-1',
    name: 'Lint rules',
    description: '',
    plugin_id: 'plugin-1',
    plugin_name: 'Team tools',
    scope: 'personal',
  },
]
const files: FileNode[] = [{ name: 'notes.md', path: 'notes.md', type: 'file', size: 1 }]

/**
 * A host like the chat panel and chat home: it renders the composer's mirrored
 * `@`/`/` list itself and passes fresh group objects on every render.
 */
function mountHost() {
  const reports = vi.fn()
  const busyMessage = ref('')
  const Host = defineComponent({
    setup() {
      const input = ref<{ chooseMention: (candidate: MentionCandidate) => void } | null>(null)
      const mirror = useMentionMirror(input)
      return () =>
        h('div', [
          h(
            'ul',
            { 'data-testid': 'host-sheet' },
            mirror.mentionCandidates.value.map((candidate) => h('li', candidate.label)),
          ),
          h(HarnessChatInput, {
            ref: input,
            session: { workspaceId: 'ws-1' },
            run: { busyMessage: busyMessage.value },
            files,
            skillOptions: skills,
            mentionControl: { activeIndex: mirror.mentionActiveIndex.value },
            onMentionChange: (
              open: boolean,
              query: string,
              candidates: MentionCandidate[],
              index: number,
            ) => {
              reports(open, query)
              mirror.handleMentionMirror(open, query, candidates, index)
            },
            onMentionSelect: mirror.handleMentionSelect,
          }),
        ])
    },
  })
  return { wrapper: mount(Host), reports, busyMessage }
}

describe('HarnessChatInput in a host that mirrors its suggestions', () => {
  beforeEach(setupComposer)

  it.for([
    { trigger: '/', label: 'Lint rules' },
    { trigger: '@', label: 'notes.md' },
  ])('mirrors the $trigger list and stays quiet on host renders', async ({ trigger, label }) => {
    const { wrapper, reports, busyMessage } = mountHost()
    await flushPromises()

    await setEditorText(wrapper, trigger)
    await flushPromises()
    expect(wrapper.get('[data-testid="host-sheet"]').text()).toContain(label)
    expect(reports).toHaveBeenLastCalledWith(true, '')

    reports.mockClear()
    busyMessage.value = 'Waiting for the workspace'
    await flushPromises()
    expect(wrapper.text()).toContain('Waiting for the workspace')
    expect(reports).not.toHaveBeenCalled()
  })

  it('inserts what the host picks from the mirrored list', async () => {
    const { wrapper } = mountHost()
    await flushPromises()
    const editor = wrapper.get('[data-testid="composer-textarea"]')

    await setEditorText(wrapper, '/')
    await flushPromises()
    await editor.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.find('[data-testid="composer-skill-chip-skill-1"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="host-sheet"]').text()).toBe('')

    await setEditorText(wrapper, '@notes')
    await flushPromises()
    await editor.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(editorText(wrapper)).toBe('@file:notes.md ')
  })
})
