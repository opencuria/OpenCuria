import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'

import { getMonacoModel, loadMonaco } from '@/lib/monaco'
import { updateMonacoModel } from '@/lib/monacoModel'
import MonacoEditor from './MonacoEditor.vue'

enableAutoUnmount(afterEach)

type Listener = (event?: unknown) => void

/** The parts of a Monaco code editor the component drives. */
class FakeCodeEditor {
  readonly listeners = new Map<string, Listener[]>()
  readonly actions = new Map<string, () => void>()
  focused = false
  disposed = false

  constructor(
    readonly options: Record<string, unknown>,
    public model: { value: string } | null,
  ) {}

  private subscribe(name: string) {
    return (listener: Listener) => {
      this.listeners.set(name, [...(this.listeners.get(name) ?? []), listener])
      return { dispose: () => this.listeners.set(name, []) }
    }
  }

  onDidChangeCursorSelection = this.subscribe('selection')
  onDidChangeModelContent = this.subscribe('content')
  onDidScrollChange = this.subscribe('scroll')
  onDidLayoutChange = this.subscribe('layout')

  fire(name: string, event?: unknown): void {
    for (const listener of this.listeners.get(name) ?? []) listener(event)
  }

  /** Select whole lines `start`..`end` (inclusive). */
  select(start: number, end: number): void {
    const selection = {
      isEmpty: () => false,
      startLineNumber: start,
      endLineNumber: end + 1,
      endColumn: 1,
    }
    this.fire('selection', { selection })
  }

  addAction(action: { id: string; run: () => void }) {
    this.actions.set(action.id, action.run)
    return { dispose: () => this.actions.delete(action.id) }
  }

  getModel() {
    return this.model
  }

  updateOptions(options: Record<string, unknown>): void {
    Object.assign(this.options, options)
  }

  /** The editor's element; `layOut` gives it a place on the page. */
  dom: HTMLElement | null = null
  scrollTop = 0

  saveViewState = () => null
  restoreViewState = () => undefined
  getDomNode = () => this.dom
  getScrollTop = () => this.scrollTop
  /** Every line is 20 px high. */
  getTopForLineNumber = (line: number) => line * 20
  focus(): void {
    this.focused = true
  }
  dispose(): void {
    this.disposed = true
  }
}

type FakeDiffEditor = ReturnType<typeof createDiffEditor>

const runtime = vi.hoisted(() => ({
  texts: [] as FakeCodeEditor[],
  diffs: [] as FakeDiffEditor[],
}))

vi.mock('@/lib/monacoModel', () => ({
  updateMonacoModel: vi.fn((model: { value: string }, value: string) => {
    model.value = value
    // Monaco reports its own model updates as content changes.
    for (const editor of runtime.texts) if (editor.model === model) editor.fire('content')
  }),
}))
vi.mock('@/lib/monaco', () => ({
  loadMonaco: vi.fn(() => Promise.resolve(fakeRuntime())),
  monacoEditorOptions: { minimap: { enabled: false } },
  getMonacoModel: vi.fn((_runtime: unknown, key: string, _path: string, value: string) => ({
    key,
    value,
    getValue(this: { value: string }) {
      return this.value
    },
    getLineCount(this: { value: string }) {
      return this.value.split('\n').length
    },
  })),
  getMonacoViewState: () => null,
  saveMonacoViewState: vi.fn(),
}))

/** A diff editor over two fake code editors; `setLineChanges` plays Monaco's diff update. */
function createDiffEditor(options: Record<string, unknown>) {
  let lineChanges: unknown[] = []
  const original = new FakeCodeEditor(options, null)
  const modified = new FakeCodeEditor(options, null)
  const diff = {
    original,
    modified,
    goToDiff: vi.fn(),
    setModel: (models: { original: { value: string }; modified: { value: string } }) => {
      original.model = models.original
      modified.model = models.modified
    },
    getOriginalEditor: () => original,
    getModifiedEditor: () => modified,
    onDidUpdateDiff: (listener: Listener) => {
      modified.listeners.set('diff', [listener])
      return { dispose: () => undefined }
    },
    /** Report the line changes Monaco computed, then notify like Monaco. */
    setLineChanges: (changes: unknown[]) => {
      lineChanges = changes
      modified.fire('diff')
    },
    getLineChanges: () => lineChanges,
    updateOptions: (next: Record<string, unknown>) => {
      modified.updateOptions(next)
    },
    saveViewState: () => null,
    restoreViewState: () => undefined,
    dispose: () => {
      modified.dispose()
    },
  }
  return diff
}

function fakeRuntime() {
  return {
    KeyMod: { CtrlCmd: 2048 },
    KeyCode: { KeyS: 49 },
    editor: {
      create: (_host: unknown, options: Record<string, unknown> & { model: { value: string } }) => {
        const created = new FakeCodeEditor(options, options.model)
        runtime.texts.push(created)
        return created
      },
      createDiffEditor: (_host: unknown, options: Record<string, unknown>) => {
        const diff = createDiffEditor(options)
        runtime.diffs.push(diff)
        return diff
      },
    },
  }
}

/** Line 2 changed on both sides. */
const CHANGE = {
  originalStartLineNumber: 2,
  originalEndLineNumber: 2,
  modifiedStartLineNumber: 2,
  modifiedEndLineNumber: 2,
}

async function mountEditor(props: Record<string, unknown> = {}) {
  const wrapper = mount(MonacoEditor, {
    props: { modelValue: 'a\nb\n', path: '/workspace/a.ts', ...props },
  })
  await flushPromises()
  return wrapper
}

function lastText(): FakeCodeEditor {
  const editor = runtime.texts[runtime.texts.length - 1]
  if (!editor) throw new Error('no text editor')
  return editor
}

function lastDiff() {
  const diff = runtime.diffs[runtime.diffs.length - 1]
  if (!diff) throw new Error('no diff editor')
  return diff
}

function button(wrapper: Awaited<ReturnType<typeof mountEditor>>, label: string) {
  const found = wrapper
    .findAll('button')
    .find((candidate) => candidate.text() === label || candidate.attributes('title') === label)
  if (!found) throw new Error(`no button ${label}`)
  return found
}

/** Animation frames the editor requested and has not cancelled; `runFrames` runs them. */
const frames = new Map<number, FrameRequestCallback>()
let lastFrame = 0

function runFrames(): void {
  const pending = [...frames.values()]
  frames.clear()
  for (const callback of pending) callback(0)
}

function rect(left: number, top: number, width: number, height: number): DOMRect {
  const box = { left, top, width, height, right: left + width, bottom: top + height }
  return { ...box, x: left, y: top, toJSON: () => box }
}

/**
 * jsdom does no layout: the host spans 200 px from y=100 (x=10), the modified
 * editor starts 10 px lower (x=50), so line n of the file sits at 10 + 20n.
 */
function layOut(wrapper: Awaited<ReturnType<typeof mountEditor>>, diff: FakeDiffEditor): void {
  vi.spyOn(wrapper.element, 'getBoundingClientRect').mockReturnValue(rect(10, 100, 400, 200))
  const dom = document.createElement('div')
  vi.spyOn(dom, 'getBoundingClientRect').mockReturnValue(rect(50, 110, 300, 190))
  diff.modified.dom = dom
}

/** Where the inline actions of each change in view are, as `top,left` in px. */
function inlineActions(wrapper: Awaited<ReturnType<typeof mountEditor>>): string[] {
  return wrapper
    .findAll('[aria-label="Stage change"], [aria-label="Unstage change"]')
    .map((found) => {
      const style = found.element.parentElement?.style
      return `${style?.top ?? ''},${style?.left ?? ''}`
    })
}

beforeEach(() => {
  runtime.texts = []
  runtime.diffs = []
  vi.mocked(getMonacoModel).mockClear()
  vi.mocked(updateMonacoModel).mockClear()
  frames.clear()
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
    lastFrame += 1
    frames.set(lastFrame, callback)
    return lastFrame
  })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => {
    frames.delete(id)
  })
  // Runs after afterEach, so the auto-unmount above still cancels with the stub.
  return () => {
    vi.unstubAllGlobals()
  }
})

describe('MonacoEditor text mode', () => {
  it('opens the file model, focuses it and syncs edits both ways', async () => {
    const wrapper = await mountEditor({ modelKey: 'doc-1', readOnly: true })
    expect(wrapper.find('[role="status"]').exists()).toBe(false)
    expect(getMonacoModel).toHaveBeenCalledWith(
      expect.anything(),
      'doc-1',
      '/workspace/a.ts',
      'a\nb\n',
    )
    const editor = lastText()
    expect(editor.focused).toBe(true)
    expect(editor.options).toMatchObject({ readOnly: true, ariaLabel: '/workspace/a.ts' })

    if (editor.model) editor.model.value = 'typed'
    editor.fire('content')
    expect(wrapper.emitted('update:modelValue')).toEqual([['typed']])

    await wrapper.setProps({ modelValue: 'from disk', readOnly: false })
    expect(updateMonacoModel).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('update:modelValue')).toEqual([['typed']])
    expect(editor.model?.value).toBe('from disk')
    expect(editor.options['readOnly']).toBe(false)
  })

  it('saves with the editor action unless read-only', async () => {
    const wrapper = await mountEditor({ readOnly: true })
    const save = lastText().actions.get('opencuria.save')
    save?.()
    expect(wrapper.emitted('save')).toBeUndefined()
    await wrapper.setProps({ readOnly: false })
    save?.()
    expect(wrapper.emitted('save')).toHaveLength(1)
    expect(lastText().actions.has('opencuria.stage-selection')).toBe(false)
  })

  it('reports line selections and rebuilds the editor for another file', async () => {
    const wrapper = await mountEditor()
    const first = lastText()
    first.select(3, 4)
    expect(wrapper.emitted('selection')).toEqual([[{ side: 'modified', startLine: 3, endLine: 5 }]])
    await wrapper.setProps({ path: '/workspace/b.ts' })
    expect(first.disposed).toBe(true)
    expect(runtime.texts).toHaveLength(2)
  })

  it('shows why the editor could not load', async () => {
    vi.mocked(loadMonaco).mockRejectedValueOnce(new Error('Worker blocked'))
    const wrapper = await mountEditor()
    expect(wrapper.get('[role="alert"]').text()).toBe('Worker blocked')
    expect(wrapper.find('[role="status"]').exists()).toBe(false)
  })
})

describe('MonacoEditor diff mode', () => {
  it('compares the original with the buffer and steps through changes', async () => {
    const wrapper = await mountEditor({ diff: true, original: 'a\nB\n' })
    const diff = lastDiff()
    expect(diff.original.model).toMatchObject({ key: '/workspace/a.ts:original', value: 'a\nB\n' })
    expect(button(wrapper, 'Next change').attributes('disabled')).toBeDefined()
    diff.setLineChanges([CHANGE])
    await flushPromises()
    await button(wrapper, 'Next change').trigger('click')
    await button(wrapper, 'Previous change').trigger('click')
    expect(diff.goToDiff).toHaveBeenNthCalledWith(1, 'next')
    expect(diff.goToDiff).toHaveBeenNthCalledWith(2, 'previous')
    await wrapper.setProps({ original: 'new base' })
    expect(diff.original.model?.value).toBe('new base')
  })

  it('stages or reverts the selected change when Git actions are enabled', async () => {
    const wrapper = await mountEditor({ diff: true, gitActionsEnabled: true })
    const diff = lastDiff()
    diff.setLineChanges([CHANGE])
    expect(wrapper.text()).not.toContain('Stage selection')
    diff.modified.select(2, 2)
    await flushPromises()
    await button(wrapper, 'Stage selection').trigger('click')
    await button(wrapper, 'Revert selected lines').trigger('click')
    const selection = { side: 'modified', startLine: 2, endLine: 3 }
    const change = { originalStart: 2, originalEnd: 3, modifiedStart: 2, modifiedEnd: 3 }
    expect(wrapper.emitted('stage')).toEqual([[{ ...change, selection, additionalChanges: [] }]])
    expect(wrapper.emitted('discard')).toEqual([[{ ...change, selection, additionalChanges: [] }]])
    diff.modified.actions.get('opencuria.stage-selection')?.()
    expect(wrapper.emitted('stage')).toHaveLength(2)
  })

  it('never reverts staged changes and does nothing while busy or without Git actions', async () => {
    const staged = await mountEditor({ diff: true, gitActionsEnabled: true, staged: true })
    lastDiff().setLineChanges([CHANGE])
    lastDiff().modified.select(2, 2)
    await flushPromises()
    expect(staged.text()).toContain('Unstage selection')
    expect(staged.find('[aria-label="Revert selected lines"]').exists()).toBe(false)
    lastDiff().modified.actions.get('opencuria.discard-selection')?.()
    expect(staged.emitted('discard')).toBeUndefined()

    await staged.setProps({ busy: true })
    expect(button(staged, 'Unstage selection').attributes('disabled')).toBeDefined()
    lastDiff().modified.actions.get('opencuria.stage-selection')?.()
    expect(staged.emitted('stage')).toBeUndefined()

    const readOnlyDiff = await mountEditor({ diff: true })
    lastDiff().setLineChanges([CHANGE])
    lastDiff().modified.select(2, 2)
    await flushPromises()
    expect(readOnlyDiff.text()).not.toContain('Stage selection')
    lastDiff().modified.actions.get('opencuria.stage-selection')?.()
    expect(readOnlyDiff.emitted('stage')).toBeUndefined()
  })
})

/** Line 9 changed on both sides. */
const LATER = {
  originalStartLineNumber: 9,
  originalEndLineNumber: 9,
  modifiedStartLineNumber: 9,
  modifiedEndLineNumber: 9,
}
const TEN_LINES = Array.from({ length: 10 }, (_, index) => `line ${String(index + 1)}`).join('\n')

describe('MonacoEditor inline change actions', () => {
  it('puts stage and revert beside each change in view and follows scrolling', async () => {
    const wrapper = await mountEditor({
      diff: true,
      gitActionsEnabled: true,
      modelValue: TEN_LINES,
    })
    const diff = lastDiff()
    layOut(wrapper, diff)
    diff.setLineChanges([CHANGE, LATER])
    runFrames()
    await flushPromises()
    // Line 9 would end below the host (10 + 180 + 22 > 200).
    expect(inlineActions(wrapper)).toEqual(['50px,42px'])

    diff.modified.scrollTop = 45
    diff.modified.fire('scroll')
    runFrames()
    await flushPromises()
    // Line 2 scrolled above the editor's top (10 + 40 - 45 < 10).
    expect(inlineActions(wrapper)).toEqual(['145px,42px'])
    await button(wrapper, 'Stage change').trigger('click')
    await button(wrapper, 'Revert change').trigger('click')
    const later = { originalStart: 9, originalEnd: 10, modifiedStart: 9, modifiedEnd: 10 }
    expect(wrapper.emitted('stage')).toEqual([[later]])
    expect(wrapper.emitted('discard')).toEqual([[later]])
  })

  it('anchors a change past the last line at that line and never offers to revert staged ones', async () => {
    const wrapper = await mountEditor({
      diff: true,
      gitActionsEnabled: true,
      staged: true,
      modelValue: 'a\nb\nc',
    })
    const diff = lastDiff()
    layOut(wrapper, diff)
    // Lines 4-5 deleted after the last line: Monaco names line 3 with an empty end.
    diff.setLineChanges([
      {
        originalStartLineNumber: 4,
        originalEndLineNumber: 5,
        modifiedStartLineNumber: 3,
        modifiedEndLineNumber: 0,
      },
    ])
    runFrames()
    await flushPromises()
    expect(inlineActions(wrapper)).toEqual(['70px,42px'])
    expect(wrapper.find('[aria-label="Revert change"]').exists()).toBe(false)
    await button(wrapper, 'Unstage change').trigger('click')
    expect(wrapper.emitted('stage')).toEqual([
      [{ originalStart: 4, originalEnd: 6, modifiedStart: 4, modifiedEnd: 4 }],
    ])
    await wrapper.setProps({ busy: true })
    expect(button(wrapper, 'Unstage change').attributes('disabled')).toBeDefined()
  })

  it('measures once per frame, only while the diff is shown, and cancels the frame on unmount', async () => {
    const wrapper = await mountEditor({ diff: true, gitActionsEnabled: true })
    const diff = lastDiff()
    diff.setLineChanges([CHANGE])
    diff.modified.fire('scroll')
    diff.modified.fire('layout')
    expect(frames.size).toBe(1)
    // Before the editor has an element there is nothing to measure.
    runFrames()
    await flushPromises()
    expect(inlineActions(wrapper)).toEqual([])

    layOut(wrapper, diff)
    diff.modified.fire('layout')
    await wrapper.setProps({ diff: false })
    // The diff editor is gone when its frame comes.
    expect(() => {
      runFrames()
    }).not.toThrow()
    expect(runtime.texts).toHaveLength(1)

    await wrapper.setProps({ diff: true })
    lastDiff().setLineChanges([CHANGE])
    expect(frames.size).toBe(1)
    wrapper.unmount()
    expect(frames.size).toBe(0)
  })
})
