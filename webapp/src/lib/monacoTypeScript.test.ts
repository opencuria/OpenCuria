import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { stopIdleTypeScriptWorkers } from './monacoTypeScript'

const IDLE_MS = 2 * 60 * 1000

/** One language's defaults; setting an option is what stops its worker. */
function fakeDefaults() {
  return {
    workerOptions: { customWorkerPath: 'kept' },
    getDiagnosticsOptions: () => ({ noSemanticValidation: true, onlyVisible: false }),
    setDiagnosticsOptions: vi.fn(),
    setWorkerOptions: vi.fn(),
  }
}

/** A model whose place in an editor the test decides. */
function fakeModel(language: string) {
  const listeners: (() => void)[] = []
  let attached = false
  return {
    getLanguageId: () => language,
    isAttachedToEditor: () => attached,
    onDidChangeAttached: (listener: () => void) => {
      listeners.push(listener)
      return { dispose: () => undefined }
    },
    show(next: boolean): void {
      attached = next
      for (const listener of listeners) listener()
    },
  }
}

type FakeModel = ReturnType<typeof fakeModel>

function setup() {
  const models: FakeModel[] = []
  const created: ((model: FakeModel) => void)[] = []
  const typescript = fakeDefaults()
  const javascript = fakeDefaults()
  stopIdleTypeScriptWorkers(
    {
      getModels: () => models,
      onDidCreateModel: (listener) => {
        created.push(listener)
        return { dispose: () => undefined }
      },
    },
    { typescriptDefaults: typescript, javascriptDefaults: javascript },
  )
  /** Open a file of `language` in an editor. */
  function open(language: string): FakeModel {
    const model = fakeModel(language)
    models.push(model)
    for (const listener of created) listener(model)
    model.show(true)
    return model
  }
  return { open, typescript, javascript }
}

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

it('stops the worker of a language no editor has shown for two minutes', () => {
  const { open, typescript, javascript } = setup()
  const first = open('typescript')
  const second = open('typescript')
  open('javascript')
  open('python').show(false)
  first.show(false)
  vi.advanceTimersByTime(IDLE_MS)
  expect(typescript.setWorkerOptions).not.toHaveBeenCalled()

  second.show(false)
  vi.advanceTimersByTime(IDLE_MS - 1)
  expect(typescript.setWorkerOptions).not.toHaveBeenCalled()
  vi.advanceTimersByTime(1)
  expect(typescript.setWorkerOptions).toHaveBeenCalledExactlyOnceWith(typescript.workerOptions)
  expect(javascript.setWorkerOptions).not.toHaveBeenCalled()
})

it('keeps the worker while the user goes from file to file', () => {
  const { open, typescript } = setup()
  for (let file = 0; file < 5; file++) {
    const model = open('typescript')
    vi.advanceTimersByTime(IDLE_MS)
    model.show(false)
    vi.advanceTimersByTime(IDLE_MS / 2)
  }
  open('typescript')
  vi.advanceTimersByTime(10 * IDLE_MS)
  expect(typescript.setWorkerOptions).not.toHaveBeenCalled()
})

it('checks only files that show, so a hidden tab never starts the worker again', () => {
  const { typescript, javascript } = setup()
  const expected = { noSemanticValidation: true, onlyVisible: true }
  expect(typescript.setDiagnosticsOptions).toHaveBeenCalledExactlyOnceWith(expected)
  expect(javascript.setDiagnosticsOptions).toHaveBeenCalledExactlyOnceWith(expected)
})
