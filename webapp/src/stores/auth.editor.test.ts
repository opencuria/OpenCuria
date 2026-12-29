import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from './auth'
import { useEditorStore } from './editor'
import { getMe } from '@/services/auth.api'
import type { Organization } from '@opencuria/client/types/account'
import { present } from '@/components/queries.fixtures'

vi.mock('@/services/editor.api', () => ({
  readEditorFile: vi.fn((_workspace: string, path: string) =>
    Promise.resolve({
      path,
      content: 'private text',
      revision: 'revision',
    }),
  ),
}))
vi.mock('@/services/auth.api', async () => {
  const actual = await vi.importActual<typeof import('@/services/auth.api')>('@/services/auth.api')
  return { ...actual, getMe: vi.fn() }
})

const user = {
  id: 17,
  email: 'user@example.com',
  first_name: '',
  last_name: '',
  is_instance_admin: false,
  has_password: true,
}
const org: Organization = { id: 'org-a', name: 'A', slug: 'a', role: 'admin', created_at: '' }
const nextOrg: Organization = { ...org, id: 'org-b' }

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('editor authentication boundaries', () => {
  it.each(['logout', 'organization', 'user', 'membership'] as const)(
    'clears private buffers on %s changes',
    async (change) => {
      const auth = useAuthStore()
      auth.user = user
      auth.organizations = [org, nextOrg]
      auth.activeOrganizationId = org.id
      const editor = useEditorStore()
      await editor.openFile('workspace-a', '/workspace/private.txt')
      editor.updateContent(present(editor.activeTab).id, 'private draft')
      expect(editor.hasUnsavedChanges).toBe(true)

      if (change === 'logout') await auth.logout()
      else if (change === 'organization') auth.setActiveOrganization(nextOrg.id)
      else {
        vi.mocked(getMe).mockResolvedValueOnce({
          ...(change === 'user' ? { ...user, id: 18 } : user),
          organizations: change === 'membership' ? [nextOrg] : [org],
        })
        await auth.fetchMe()
      }

      editor.setWorkspace('workspace-a')
      expect(editor.tabs).toEqual([])
      expect(editor.hasUnsavedChanges).toBe(false)
    },
  )
})
