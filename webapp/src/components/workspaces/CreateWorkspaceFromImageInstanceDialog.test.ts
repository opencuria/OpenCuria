import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { setActivePinia, createPinia } from 'pinia'
import CreateWorkspaceFromImageInstanceDialog from './CreateWorkspaceFromImageInstanceDialog.vue'
import type { ImageInstance } from '@opencuria/client/types/images'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import { buildImageInstance } from '@opencuria/client/types/images.fixtures'

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  clone: vi.fn(),
  notices: { error: vi.fn(), success: vi.fn() },
  auth: { initialized: true, user: { id: 1 }, activeOrganizationId: 'org-1' },
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/workspaces', query: {} }),
  useRouter: () => ({ push: mocks.push }),
}))
vi.mock('@/stores/images', () => ({
  useImageStore: () => ({
    createWorkspaceFromCapturedImage: mocks.clone,
  }),
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => mocks.auth }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => mocks.notices }))
vi.mock('@/stores/plugins', () => ({
  usePluginStore: () => ({
    plugins: [],
    error: null,
    loading: false,
    loadedOrgId: 'org-1',
    reload: vi.fn(),
    clear: vi.fn(),
  }),
}))
vi.mock('@/stores/credentials', () => ({
  useCredentialStore: () => ({
    credentials: [],
    error: null,
    loading: false,
    servicesLoaded: true,
    fetchCredentials: vi.fn(),
    fetchServices: vi.fn(),
  }),
}))

const imageInstance: ImageInstance = buildImageInstance({
  source_workspace_id: 'source-1',
  runner_ref: 'runner-ref',
  name: 'Captured',
  size_bytes: 10,
  status: 'ready',
  source_runner_id: 'runner-1',
  source_runner_online: true,
  created_at: '',
  created_by_id: 1,
})

const stubs = {
  WorkspacePluginCredentialSelection: {
    template: '<div />',
    props: ['pluginIds', 'credentialIds'],
  },
  ...dialogStubs,
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  mocks.clone.mockResolvedValue('new-workspace')
})

describe('CreateWorkspaceFromImageInstanceDialog', () => {
  it('submits selected plugin and credential IDs to the versioned image API without inheriting associations from the captured workspace', async () => {
    const wrapper = mount(CreateWorkspaceFromImageInstanceDialog, {
      props: { imageInstance, capturedImageId: 'image-1' },
      global: { stubs },
    })
    const vm = wrapper.vm as unknown as {
      open: boolean
      name: string
      selectedCredentialIds: string[]
      selectedPluginIds: string[]
      pluginSelectionValid: boolean
      handleSubmit: () => Promise<void>
    }
    vm.open = true
    vm.name = 'Image clone'
    vm.selectedCredentialIds = ['credential-1']
    vm.selectedPluginIds = ['plugin-1']
    vm.pluginSelectionValid = true
    await vm.handleSubmit()
    expect(mocks.clone).toHaveBeenCalledWith('image-1', {
      name: 'Image clone',
      credential_ids: ['credential-1'],
      plugin_ids: ['plugin-1'],
    })
    expect(mocks.push).toHaveBeenCalledWith('/workspaces/new-workspace')
  })

  it('does not dispatch clone creation while required dependencies are missing', async () => {
    const wrapper = mount(CreateWorkspaceFromImageInstanceDialog, {
      props: { imageInstance, capturedImageId: 'image-1' },
      global: { stubs },
    })
    const vm = wrapper.vm as unknown as {
      open: boolean
      name: string
      pluginSelectionValid: boolean
      handleSubmit: () => Promise<void>
    }
    vm.open = true
    vm.name = 'Blocked clone'
    vm.pluginSelectionValid = false
    await vm.handleSubmit()
    await flushPromises()
    expect(mocks.clone).not.toHaveBeenCalled()
  })
})
