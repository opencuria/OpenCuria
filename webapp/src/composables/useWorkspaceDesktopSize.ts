/** The desktop resolution of a workspace, from the list or the open workspace. */
import { computed } from 'vue'
import { workspaceDesktopSize } from '@opencuria/chat-core/desktopSurface'
import { useWorkspaceStore } from '@/stores/workspaces'

export function useWorkspaceDesktopSize(workspaceId: () => string) {
  const workspaceStore = useWorkspaceStore()
  return computed(() => {
    const id = workspaceId()
    const listed = workspaceStore.workspaces.find((entry) => entry.id === id)
    const active = workspaceStore.activeWorkspace?.id === id ? workspaceStore.activeWorkspace : null
    return workspaceDesktopSize(listed ?? active)
  })
}
