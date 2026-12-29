import { describe, expect, it } from 'vitest'
import { ApiRequestError } from '@opencuria/client/api'

import {
  bufferPath,
  createTabState,
  documentKey,
  emptyDocument,
  fileErrorMessage,
  isDirty,
  isStaleDocument,
  projectTab,
  utf8Size,
  worktreePath,
} from './model'

describe('editor model', () => {
  it('keys documents per workspace and path without collisions', () => {
    expect(documentKey('ws', '/workspace/a')).toBe('["ws","/workspace/a"]')
    expect(documentKey('ws","x', 'y')).not.toBe(documentKey('ws', 'x","y'))
  })

  it('finds the buffer a tab edits, if any', () => {
    expect(bufferPath({ id: 't', workspaceId: 'ws', kind: 'file', path: '/workspace/a.ts' })).toBe(
      '/workspace/a.ts',
    )
    expect(
      bufferPath({
        id: 't',
        workspaceId: 'ws',
        kind: 'diff',
        path: 'src/a.ts',
        repoPath: '/workspace/r/',
      }),
    ).toBe('/workspace/r/src/a.ts')
    expect(
      bufferPath({
        id: 't',
        workspaceId: 'ws',
        kind: 'diff',
        path: 'a',
        repoPath: '/r',
        staged: true,
      }),
    ).toBeNull()
    expect(
      bufferPath({ id: 't', workspaceId: 'ws', kind: 'commit', path: 'a', repoPath: '/r' }),
    ).toBeNull()
    expect(worktreePath({ repoPath: '/workspace/r', path: 'a.ts' })).toBe('/workspace/r/a.ts')
    expect(worktreePath({ repoPath: null, path: 'a.ts' })).toBeNull()
  })

  it('reads stale-document conflicts and error texts', () => {
    expect(isStaleDocument(new ApiRequestError(409, 'Changed', 'stale_document'))).toBe(true)
    expect(isStaleDocument(new ApiRequestError(409, 'Busy', 'conflict'))).toBe(false)
    expect(isStaleDocument(new ApiRequestError(400, 'Changed', 'stale_document'))).toBe(false)
    expect(isStaleDocument(new Error('stale_document'))).toBe(false)
    expect(fileErrorMessage(new Error('Too large'))).toBe('Too large')
    expect(fileErrorMessage('x')).toBe('Unable to load the file. Please retry.')
  })

  it('counts UTF-8 bytes and dirty buffers', () => {
    expect(utf8Size('aé€😀')).toBe(1 + 2 + 3 + 4)
    const document = emptyDocument('ws', '/workspace/a')
    expect(isDirty(document)).toBe(false)
    expect(isDirty({ ...document, content: 'changed' })).toBe(true)
  })

  it('opens tabs named after their file with Git defaults', () => {
    const tab = createTabState(
      {
        id: 't1',
        workspaceId: 'ws',
        kind: 'diff',
        path: 'src/new.ts',
        repoPath: '/r',
        oldPath: 'src/old.ts',
      },
      'key',
    )
    expect(tab).toMatchObject({
      name: 'new.ts',
      repoPath: '/r',
      staged: false,
      commitHash: null,
      oldPath: 'src/old.ts',
      documentKey: 'key',
      markdownPreview: true,
      loaded: false,
    })
    expect(
      createTabState({ id: 't', workspaceId: 'ws', kind: 'file', path: 'dir/' }, null).name,
    ).toBe('dir/')
    expect(
      createTabState({ id: 't', workspaceId: 'ws', kind: 'file', path: 'a' }, null).oldPath,
    ).toBe('a')
  })

  it('shows a file tab through its shared buffer', () => {
    const tab = { ...createTabState({ id: 't', workspaceId: 'ws', kind: 'file', path: '/a' }, 'k') }
    const document = {
      ...emptyDocument('ws', '/a'),
      content: 'new',
      savedContent: 'old',
      loaded: true,
      loading: true,
      error: 'Disk full',
      readOnly: false,
    }
    expect(projectTab(tab, document)).toMatchObject({
      content: 'new',
      savedContent: 'old',
      originalContent: 'old',
      dirty: true,
      loaded: true,
      loading: true,
      error: 'Disk full',
      readOnly: false,
    })
    // The tab's own error and conflict win.
    expect(projectTab({ ...tab, error: 'Tab error', conflict: true }, document)).toMatchObject({
      error: 'Tab error',
      conflict: true,
    })
  })

  it('shows a diff tab without a buffer as read-only Git content', () => {
    const diff = {
      ...createTabState(
        { id: 'd', workspaceId: 'ws', kind: 'diff', path: 'a', repoPath: '/r', staged: true },
        null,
      ),
      content: 'index side',
      originalContent: 'head side',
      loaded: true,
    }
    expect(projectTab(diff, undefined)).toMatchObject({
      content: 'index side',
      originalContent: 'head side',
      savedContent: 'index side',
      dirty: false,
      readOnly: true,
      loaded: true,
    })
    const file = createTabState({ id: 'f', workspaceId: 'ws', kind: 'file', path: '/a' }, 'k')
    expect(projectTab({ ...file, originalContent: 'x', loaded: true }, undefined)).toMatchObject({
      originalContent: '',
      loaded: false,
    })
  })
})
