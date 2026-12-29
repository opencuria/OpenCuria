import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import { disposeEditorModel } from './editorModelLifecycle'
import { getMonacoModel, getMonacoViewState, loadMonaco, saveMonacoViewState } from './monaco'

/** A text model that records how its value changes. */
class FakeModel {
  disposed = false
  edits: string[] = []
  constructor(
    public value: string,
    public language: string,
    public uri: unknown,
  ) {}
  getValue(): string {
    return this.value
  }
  setValue(value: string): void {
    this.value = value
  }
  isDisposed(): boolean {
    return this.disposed
  }
  dispose(): void {
    this.disposed = true
  }
  pushStackElement(): void {
    // The undo stack is not modelled.
  }
  getFullModelRange() {
    return { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 1 }
  }
  pushEditOperations(_selections: unknown, edits: { text: string }[]): null {
    const text = edits[0]?.text ?? ''
    this.edits.push(text)
    this.value = text
    return null
  }
  pushEOL(): void {
    // End-of-line changes are not modelled.
  }
}

const fake = vi.hoisted(() => {
  const workers: string[] = []
  return {
    themes: [] as { name: string; base: string; colors: Record<string, string> }[],
    workers,
    /** A worker class that records which worker was started. */
    worker: (name: string) =>
      class {
        constructor() {
          workers.push(name)
        }
        terminate(): void {
          workers.splice(workers.indexOf(name), 1)
        }
      },
  }
})

vi.mock('./monacoFeatures', () => ({}))
const languageDefaults = vi.hoisted(() => ({ typescriptDefaults: {}, javascriptDefaults: {} }))
vi.mock('monaco-editor/languages/features/typescript/register.js', () => languageDefaults)
const stopIdleTypeScriptWorkers = vi.hoisted(() => vi.fn())
vi.mock('./monacoTypeScript', () => ({ stopIdleTypeScriptWorkers }))
vi.mock('monaco-editor/editor.js', () => ({
  Uri: { from: (parts: Record<string, string>) => parts },
  editor: {
    createModel: (value: string, language: string, uri: unknown) =>
      new FakeModel(value, language, uri),
    defineTheme: (name: string, theme: { base: string; colors: Record<string, string> }) => {
      fake.themes.push({ name, base: theme.base, colors: theme.colors })
    },
    setTheme: () => undefined,
  },
  languages: {
    getLanguages: () => [
      { id: 'typescript', extensions: ['.ts', '.tsx'] },
      { id: 'dockerfile', filenames: ['Dockerfile'] },
      { id: 'markdown', extensions: ['.md'] },
    ],
  },
}))
vi.mock('monaco-editor/editor/editor.worker.js?monaco-worker', () => ({
  default: fake.worker('editor'),
}))
vi.mock('monaco-editor/languages/features/json/json.worker.js?monaco-worker', () => ({
  default: fake.worker('json'),
}))
vi.mock('monaco-editor/languages/features/css/css.worker.js?monaco-worker', () => ({
  default: fake.worker('css'),
}))
vi.mock('monaco-editor/languages/features/html/html.worker.js?monaco-worker', () => ({
  default: fake.worker('html'),
}))
vi.mock('monaco-editor/languages/features/typescript/ts.worker.js?monaco-worker', () => ({
  default: fake.worker('typescript'),
}))

afterEach(() => {
  document.documentElement.className = ''
  document.documentElement.style.cssText = ''
})

describe('monaco', () => {
  it('loads the runtime once, themed like the app, with local workers', async () => {
    document.documentElement.style.setProperty('--background', '#101010')
    const monaco = await loadMonaco()
    expect(await loadMonaco()).toBe(monaco)
    expect(stopIdleTypeScriptWorkers).toHaveBeenCalledExactlyOnceWith(
      monaco.editor,
      expect.objectContaining(languageDefaults),
    )
    const light = fake.themes[fake.themes.length - 1]
    expect(light?.base).toBe('vs')
    expect(light?.colors['editor.background']).toBe('#101010')
    // Values that are not plain hex colours fall back to the scheme's own.
    expect(light?.colors['editor.foreground']).toBe('#18181b')

    document.documentElement.classList.add('dark')
    await nextTick()
    await vi.waitFor(() => {
      expect(fake.themes[fake.themes.length - 1]?.base).toBe('vs-dark')
    })

    const environment = self.MonacoEnvironment
    for (const label of ['json', 'scss', 'razor', 'javascript', 'yaml'])
      void environment?.getWorker?.('id', label)
    expect(fake.workers).toEqual(['json', 'css', 'html', 'typescript', 'editor'])
  })

  it('creates one model per key with the language of its path', async () => {
    const monaco = await loadMonaco()
    const model = (path: string) => getMonacoModel(monaco, `k:${path}`, path, 'text')
    expect(model('/workspace/a.ts')).toMatchObject({
      language: 'typescript',
      uri: {
        scheme: 'opencuria',
        authority: 'editor',
        path: '/k%3A%2Fworkspace%2Fa.ts/workspace/a.ts',
      },
    })
    expect(model('/workspace/App.vue')).toMatchObject({ language: 'html' })
    expect(model('/workspace/pyproject.toml')).toMatchObject({ language: 'ini' })
    expect(model('/workspace/.env.local')).toMatchObject({ language: 'ini' })
    expect(model('/workspace/Dockerfile')).toMatchObject({ language: 'dockerfile' })
    expect(model('/workspace/README.MD')).toMatchObject({ language: 'markdown' })
    expect(model('/workspace/Makefile')).toMatchObject({ language: 'plaintext' })
  })

  it('reuses a live model, updating its text, and replaces a disposed one', async () => {
    const monaco = await loadMonaco()
    const first = getMonacoModel(monaco, 'reuse', '/workspace/a.ts', 'one')
    const again = getMonacoModel(monaco, 'reuse', '/workspace/a.ts', 'two')
    expect(again).toBe(first)
    expect(first.getValue()).toBe('two')
    first.dispose()
    const fresh = getMonacoModel(monaco, 'reuse', '/workspace/a.ts', 'three')
    expect(fresh).not.toBe(first)
    expect(fresh.getValue()).toBe('three')
  })

  it('keeps view states and drops them with the closed tab', async () => {
    const monaco = await loadMonaco()
    const text = getMonacoModel(monaco, 'tab', '/workspace/a.ts', 'a')
    const original = getMonacoModel(monaco, 'tab:original', '/workspace/a.ts', 'b')
    const other = getMonacoModel(monaco, 'other', '/workspace/b.ts', 'c')
    const state = {
      cursorState: [],
      viewState: {
        scrollTop: 10,
        scrollLeft: 0,
        firstPosition: { lineNumber: 1, column: 1 },
        firstPositionDeltaTop: 0,
      },
      contributionsState: {},
    }
    saveMonacoViewState('tab:text', state)
    saveMonacoViewState('tab:diff', null)
    expect(getMonacoViewState('tab:text')).toBe(state)
    expect(getMonacoViewState('tab:diff')).toBeUndefined()

    disposeEditorModel('tab')
    expect(text.isDisposed()).toBe(true)
    expect(original.isDisposed()).toBe(true)
    expect(other.isDisposed()).toBe(false)
    expect(getMonacoViewState('tab:text')).toBeUndefined()
  })
})
