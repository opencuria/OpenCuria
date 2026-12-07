import { describe, expect, it, vi } from 'vitest'
import { reactive, ref } from 'vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import { useWorkspaceDesktopSize } from './useWorkspaceDesktopSize'

const store = reactive({ workspaces: [] as Workspace[], activeWorkspace: null as Workspace | null })
vi.mock('@/stores/workspaces', () => ({ useWorkspaceStore: () => store }))

describe('useWorkspaceDesktopSize', () => {
  it('reads the listed workspace, then the open one, then the default size', () => {
    const id = ref('listed')
    const size = useWorkspaceDesktopSize(() => id.value)
    store.workspaces = [buildWorkspace({ id: 'listed', desktop_width: 1280, desktop_height: 800 })]
    store.activeWorkspace = buildWorkspace({
      id: 'open',
      desktop_width: 2560,
      desktop_height: 1440,
    })
    expect(size.value).toEqual({ width: 1280, height: 800 })
    id.value = 'open'
    expect(size.value).toEqual({ width: 2560, height: 1440 })
    id.value = 'unknown'
    expect(size.value).toEqual({ width: 1920, height: 1080 })
  })
})
