import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { workspaceIconUrl } from '@/lib/fileIconAssets'
import WorkspaceFileIcon from './WorkspaceFileIcon.vue'

function icon(props: Record<string, unknown>) {
  return mount(WorkspaceFileIcon, { props }).get('[data-testid="workspace-file-icon"]')
}

describe('WorkspaceFileIcon', () => {
  it('picks the icon from the file name in the path', () => {
    const ts = icon({ path: '/workspace/src/main.ts' })
    expect(ts.attributes('data-icon')).toBe('typescript')
    expect(ts.attributes('src')).toBe(workspaceIconUrl('typescript', false, false))
    expect(icon({ name: 'package.json' }).attributes('data-icon')).toBe('nodejs')
    expect(icon({ path: '/workspace/unknown.zzz' }).attributes('data-icon')).toBe('file')
  })

  it('shows open and closed folders', () => {
    const closed = icon({ path: '/workspace/src', directory: true })
    const open = icon({ path: '/workspace/src', directory: true, expanded: true })
    expect(closed.attributes('src')).toBe(
      workspaceIconUrl(closed.attributes('data-icon') ?? '', true, false),
    )
    expect(open.attributes('src')).toBe(
      workspaceIconUrl(open.attributes('data-icon') ?? '', true, true),
    )
    expect(open.attributes('src')).not.toBe(closed.attributes('src'))
  })

  it('sizes the image', () => {
    const sized = icon({ path: 'a.ts', size: 24 })
    expect(sized.attributes('width')).toBe('24')
    expect((sized.element as HTMLElement).style.width).toBe('24px')
    expect(icon({ path: 'a.ts' }).attributes('height')).toBe('16')
  })
})
