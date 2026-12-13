import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { computed, reactive, ref } from 'vue'
import { MENTION_FIND_LIMIT } from '@opencuria/chat-core/harnessMentions'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'

import type { FileNode } from '@/types'
import { mountComposable } from '../composableHost.fixtures'
import { useComposerMentions, type ComposerMentionProps } from './useComposerMentions'

const explorer = vi.hoisted(() => ({ findFiles: vi.fn() }))
const socket = vi.hoisted(() => ({ subscribeToWorkspace: vi.fn(() => vi.fn()) }))
vi.mock('@/stores/fileExplorer', () => ({ useFileExplorerStore: () => explorer }))
vi.mock('@/services/socket', () => socket)

const FILES: FileNode[] = [{ name: 'app.ts', path: '/workspace/src/app.ts', type: 'file', size: 1 }]
const SKILLS: SelectableSkill[] = [
  {
    id: 'lint',
    name: 'Lint rules',
    plugin_name: 'Team',
    description: '',
    plugin_id: 'p',
    scope: 'personal',
  },
]

function setup(
  propOverrides: Partial<ComposerMentionProps> = {},
  settings = { scheduled: false, steering: false },
) {
  const prompt = ref('')
  let caret = 0
  const editor = ref({
    cursor: () => caret,
    value: () => prompt.value,
    focus: vi.fn(),
    setCursor: vi.fn((offset: number) => {
      caret = offset
    }),
  })
  const props = reactive<ComposerMentionProps>({
    workspaceId: 'ws-1',
    files: FILES,
    skillOptions: SKILLS,
    ...propOverrides,
  })
  const spies = { addSkill: vi.fn(), submit: vi.fn(), onChange: vi.fn(), onSelect: vi.fn() }
  const { result } = mountComposable(() =>
    useComposerMentions(props, {
      isScheduledTask: computed(() => settings.scheduled),
      steering: computed(() => settings.steering),
      editor,
      prompt,
      ...spies,
    }),
  )
  /** Type `text` (caret at its end) and let the composer react. */
  function type(text: string): void {
    prompt.value = text
    caret = text.length
    result.refreshComposerQuery()
  }
  return { result, prompt, props, editor, spies, type, caret: () => caret }
}

function key(name: string, init: KeyboardEventInit = {}): KeyboardEvent {
  return new KeyboardEvent('keydown', { key: name, cancelable: true, ...init })
}

beforeEach(() => {
  vi.useFakeTimers()
  explorer.findFiles.mockReset()
  explorer.findFiles.mockResolvedValue(['/workspace/lib/found.ts'])
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useComposerMentions', () => {
  it('offers agents, loaded files and searched files for an @ query', async () => {
    const { result, type } = setup()
    type('Look at @')
    await flushPromises()
    expect(explorer.findFiles).toHaveBeenCalledWith('ws-1', '', MENTION_FIND_LIMIT)
    const inserts = result.mentionCandidates.value.map((candidate) => candidate.insert)
    expect(inserts).toContain('agent:explore')
    expect(inserts).toContain('file:/workspace/src/app.ts')
    expect(inserts).toContain('file:/workspace/lib/found.ts')
    expect(result.composerKind.value).toBe('mention')
  })

  it('searches the first query at once and debounces later ones', async () => {
    const { type } = setup()
    type('@a')
    type('@ap')
    type('@app')
    expect(explorer.findFiles).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(150)
    expect(explorer.findFiles).toHaveBeenCalledTimes(2)
    expect(explorer.findFiles).toHaveBeenLastCalledWith('ws-1', 'app', MENTION_FIND_LIMIT)
    type('@agent:pl')
    await vi.advanceTimersByTimeAsync(150)
    expect(explorer.findFiles).toHaveBeenCalledTimes(2)
  })

  it('inserts the chosen mention and puts the caret after it', async () => {
    const { result, prompt, editor, type } = setup()
    type('See @app')
    const file = result.mentionCandidates.value.find((candidate) => candidate.kind === 'file')
    if (!file) throw new Error('no file candidate')
    result.chooseMention(file)
    await flushPromises()
    expect(prompt.value).toBe(`See @${file.insert} `)
    expect(editor.value.setCursor).toHaveBeenCalledWith(prompt.value.length)
    expect(result.mentionCandidates.value).toEqual([])
  })

  it('adds a skill for a / query, but not while steering', () => {
    const { result, prompt, spies, type } = setup()
    type('Please /lin')
    expect(result.composerKind.value).toBe('skill')
    const [skill] = result.mentionCandidates.value
    if (!skill) throw new Error('no skill candidate')
    result.chooseMention(skill)
    expect(spies.addSkill).toHaveBeenCalledWith('lint')
    expect(prompt.value).toBe('Please ')
    const steering = setup({}, { scheduled: false, steering: true })
    steering.type('Please /lin')
    expect(steering.result.mentionCandidates.value).toEqual([])
  })

  it('moves through the list with the arrows, chooses with Enter and closes with Escape', () => {
    const { result, spies, type } = setup()
    type('@agent:')
    const count = result.mentionCandidates.value.length
    result.onPromptKeydown(key('ArrowUp'))
    expect(result.mentionIndex.value).toBe(count - 1)
    result.onPromptKeydown(key('ArrowDown'))
    expect(result.mentionIndex.value).toBe(0)
    const escape = key('Escape')
    result.onPromptKeydown(escape)
    expect(escape.defaultPrevented).toBe(true)
    expect(result.mentionCandidates.value).toEqual([])
    type('@agent:expl')
    result.onPromptKeydown(key('Enter'))
    expect(spies.submit).not.toHaveBeenCalled()
    expect(result.mentionCandidates.value).toEqual([])
  })

  it('sends with Enter outside the list, never with Shift, IME or in a scheduled task', () => {
    const { result, spies } = setup()
    result.onPromptKeydown(key('Enter', { shiftKey: true }))
    result.onPromptKeydown(key('Enter', { isComposing: true }))
    result.onPromptKeydown(key('Enter'))
    expect(spies.submit).toHaveBeenCalledTimes(1)
    const scheduled = setup({}, { scheduled: true, steering: false })
    scheduled.result.onPromptKeydown(key('Enter'))
    expect(scheduled.spies.submit).not.toHaveBeenCalled()
  })

  it('lets a parent sheet mirror and choose suggestions in controlled mode', async () => {
    const { result, props, spies, type } = setup({ mentionControlled: true })
    type('@agent:')
    await flushPromises()
    expect(spies.onChange).toHaveBeenLastCalledWith(
      true,
      'agent:',
      result.mentionCandidates.value,
      0,
    )
    expect(result.mentionPopupCandidates.value).toEqual([])
    props.mentionActiveIndex = 2
    await flushPromises()
    expect(result.mentionIndex.value).toBe(2)
    const [first] = result.mentionCandidates.value
    if (!first) throw new Error('no candidate')
    result.requestMentionSelect(first)
    expect(spies.onSelect).toHaveBeenCalledWith(first)
  })

  it('withholds workspace files from a scheduled task without file access', async () => {
    const { result, prompt, type } = setup(
      { filesAvailable: false },
      { scheduled: true, steering: false },
    )
    type('@app')
    await flushPromises()
    expect(explorer.findFiles).not.toHaveBeenCalled()
    result.chooseMention({ kind: 'file', label: 'x', insert: 'file:/workspace/x' })
    expect(prompt.value).toBe('@app')
    expect(result.suggestionOpen.value).toBe(false)
  })

  it('drops search results for another workspace', async () => {
    let answer!: (paths: string[]) => void
    explorer.findFiles.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const { result, props, type } = setup({ files: [] })
    type('@')
    props.workspaceId = 'ws-2'
    answer(['/workspace/stale.ts'])
    await flushPromises()
    expect(result.mentionSearchPaths.value).toEqual([])
  })
})
