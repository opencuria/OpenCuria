import { describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import { onEditorModelDisposal } from '@/lib/editorModelLifecycle'
import { createTabState, emptyDocument } from './model'
import { createEditorState, documentFor, releaseClosedModels, stateFor } from './state'

describe('editor state', () => {
  it('starts empty with a new generation each time', () => {
    const first = createEditorState()
    const second = createEditorState()
    expect(second.generation).toBeGreaterThan(first.generation)
    expect(first.allTabs.value).toEqual([])
    expect(first.documents.value.size).toBe(0)
    expect(first.workspaceId.value).toBeNull()
  })

  it('finds tabs by id and the document a tab edits', () => {
    const state = createEditorState()
    const file = createTabState({ id: 'f', workspaceId: 'ws', kind: 'file', path: '/a' }, 'k')
    const staged = createTabState(
      { id: 's', workspaceId: 'ws', kind: 'diff', path: 'a', repoPath: '/r', staged: true },
      null,
    )
    state.allTabs.value = [file, staged]
    const document = emptyDocument('ws', '/a')
    state.documents.value.set('k', document)
    expect(stateFor(state, 'f')).toEqual(file)
    expect(stateFor(state, 'missing')).toBeUndefined()
    expect(documentFor(state, file)).toEqual(document)
    expect(documentFor(state, staged)).toBeUndefined()
  })

  it('disposes the models of closed tabs after the editor detached, unless reopened', async () => {
    const state = createEditorState()
    const disposed = vi.fn()
    const stop = onEditorModelDisposal(disposed)
    state.allTabs.value = [
      createTabState({ id: 'reopened', workspaceId: 'ws', kind: 'file', path: '/a' }, null),
    ]
    releaseClosedModels(state, ['closed', 'reopened'])
    expect(disposed).not.toHaveBeenCalled()
    await nextTick()
    expect(disposed.mock.calls).toEqual([['closed']])
    stop()
  })
})
