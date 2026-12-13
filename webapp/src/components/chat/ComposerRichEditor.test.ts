import { afterEach, describe, expect, it } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'

import ComposerRichEditor from './ComposerRichEditor.vue'

const FILE = '@file:/workspace/src/app.ts'
const AGENT = '@agent:explore'

let wrappers: VueWrapper[] = []

function mountEditor(modelValue: string, disabled = false) {
  const wrapper = mount(ComposerRichEditor, {
    props: {
      modelValue,
      disabled,
      'onUpdate:modelValue': (value: string) => wrapper.setProps({ modelValue: value }),
    },
    attachTo: document.body,
  })
  wrappers.push(wrapper)
  return wrapper
}

function editorOf(wrapper: VueWrapper): HTMLElement {
  return wrapper.get('[data-testid="composer-textarea"]').element as HTMLElement
}

function placeCaret(node: Node, offset: number): void {
  const range = document.createRange()
  range.setStart(node, offset)
  range.collapse(true)
  const selection = window.getSelection()
  selection?.removeAllRanges()
  selection?.addRange(range)
}

interface FakeClipboard {
  getData: (format: string) => string
  setData: (format: string, value: string) => void
}

/** jsdom has no DataTransfer: the editor reads only getData/setData. */
function clipboardEvent(type: string, text = ''): Event & { clipboardData: FakeClipboard } {
  const data = new Map<string, string>([['text/plain', text]])
  const clipboardData: FakeClipboard = {
    getData: (format) => data.get(format) ?? '',
    setData: (format, value) => {
      data.set(format, value)
    },
  }
  return Object.assign(new Event(type, { bubbles: true, cancelable: true }), { clipboardData })
}

/** The text of the last `update:modelValue`. */
function lastValue(wrapper: VueWrapper): string | undefined {
  const values = wrapper.emitted<[string]>('update:modelValue') ?? []
  return values[values.length - 1]?.[0]
}

afterEach(() => {
  for (const wrapper of wrappers) wrapper.unmount()
  wrappers = []
})

describe('ComposerRichEditor', () => {
  it('renders mentions as chips and reads the wire text back', () => {
    const wrapper = mountEditor(`Look at ${FILE} with ${AGENT} now`)
    const file = wrapper.get('[data-testid="composer-file-badge"]')
    expect(file.text()).toContain('app.ts')
    expect(file.attributes('title')).toBe('/workspace/src/app.ts')
    expect(file.attributes('contenteditable')).toBe('false')
    expect(wrapper.get('[data-testid="composer-agent-badge"]').text()).toContain(AGENT)
    expect(wrapper.vm.value()).toBe(`Look at ${FILE} with ${AGENT} now`)
  })

  it('emits typed text and turns a completed mention into a chip', async () => {
    const wrapper = mountEditor('')
    const editor = editorOf(wrapper)
    editor.append(document.createTextNode(`see ${FILE} `))
    await wrapper.get('[role="textbox"]').trigger('input')
    expect(lastValue(wrapper)).toBe(`see ${FILE} `)
    expect(wrapper.emitted('input')).toHaveLength(1)
    expect(wrapper.find('[data-testid="composer-file-badge"]').exists()).toBe(true)
  })

  it('waits for IME composition to end before reading the text', async () => {
    const wrapper = mountEditor('')
    const textbox = wrapper.get('[role="textbox"]')
    await textbox.trigger('compositionstart')
    editorOf(wrapper).append(document.createTextNode(`${FILE} `))
    await textbox.trigger('input')
    expect(wrapper.find('[data-testid="composer-file-badge"]').exists()).toBe(false)
    await textbox.trigger('compositionend')
    expect(wrapper.find('[data-testid="composer-file-badge"]').exists()).toBe(true)
    expect(lastValue(wrapper)).toBe(`${FILE} `)
  })

  it('removes a mention with its chip button', async () => {
    const wrapper = mountEditor(`a ${FILE} b`)
    await wrapper.get('[data-testid="composer-badge-remove"]').trigger('click')
    expect(lastValue(wrapper)).toBe('a b')
    expect(wrapper.find('[data-testid="composer-file-badge"]').exists()).toBe(false)
    expect(document.activeElement).toBe(editorOf(wrapper))
  })

  it('breaks the line on Shift+Enter and passes other keys on', async () => {
    const wrapper = mountEditor('ab')
    const editor = editorOf(wrapper)
    editor.focus()
    const text = editor.firstChild
    if (!text) throw new Error('no text node')
    placeCaret(text, 1)
    await wrapper.get('[role="textbox"]').trigger('keydown', { key: 'Enter', shiftKey: true })
    expect(lastValue(wrapper)).toBe('a\nb')
    expect(wrapper.emitted('keydown')).toBeUndefined()
    await wrapper.get('[role="textbox"]').trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('keydown')).toHaveLength(1)
  })

  it('pastes plain text at the caret and copies mentions as wire text', () => {
    const wrapper = mountEditor(`x ${FILE}`)
    const editor = editorOf(wrapper)
    const text = editor.firstChild
    if (!text) throw new Error('no text node')
    placeCaret(text, 1)
    editor.dispatchEvent(clipboardEvent('paste', '<b>y</b>'))
    expect(lastValue(wrapper)).toBe(`x<b>y</b> ${FILE}`)

    const range = document.createRange()
    range.selectNodeContents(editor)
    window.getSelection()?.removeAllRanges()
    window.getSelection()?.addRange(range)
    const copy = clipboardEvent('copy')
    editor.dispatchEvent(copy)
    expect(copy.defaultPrevented).toBe(true)
    expect(copy.clipboardData.getData('text/plain')).toBe(`x<b>y</b> ${FILE}`)
  })

  it('follows model changes and stays read-only while disabled', async () => {
    const wrapper = mountEditor('first', true)
    const editor = editorOf(wrapper)
    expect(editor.getAttribute('contenteditable')).toBe('false')
    await wrapper.setProps({ modelValue: `second ${AGENT}` })
    await nextTick()
    expect(editor.textContent).toContain('second')
    expect(wrapper.find('[data-testid="composer-agent-badge"]').exists()).toBe(true)
    const paste = clipboardEvent('paste', 'ignored')
    editor.dispatchEvent(paste)
    expect(paste.defaultPrevented).toBe(false)
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
  })
})
