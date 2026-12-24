import { describe, expect, it } from 'vitest'
import fileUrl from '@/assets/file-icons/file.svg?url&no-inline'
import folderOpenUrl from '@/assets/file-icons/folder-open.svg?url&no-inline'
import folderUrl from '@/assets/file-icons/folder.svg?url&no-inline'
import typescriptUrl from '@/assets/file-icons/typescript.svg?url&no-inline'

import { workspaceFileIconUrl, workspaceIconUrl } from './fileIconAssets'

describe('fileIconAssets', () => {
  it('serves the bundled icon of a key and of a path', () => {
    expect(workspaceIconUrl('typescript')).toBe(typescriptUrl)
    expect(workspaceFileIconUrl('/workspace/src/main.ts')).toBe(typescriptUrl)
    expect(workspaceFileIconUrl('/workspace/unknown.zzz')).toBe(fileUrl)
  })

  it('keeps the icons out of the code', () => {
    expect(workspaceIconUrl('typescript')).toMatch(/file-icons\/typescript\.svg/)
  })

  it('falls back to the generic file or folder icon', () => {
    expect(workspaceIconUrl('no-such-icon')).toBe(fileUrl)
    expect(workspaceIconUrl('no-such-icon', true)).toBe(folderUrl)
    expect(workspaceIconUrl('no-such-icon', true, true)).toBe(folderOpenUrl)
    expect(new Set([fileUrl, folderUrl, folderOpenUrl, typescriptUrl]).size).toBe(4)
  })
})
