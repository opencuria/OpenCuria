import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { setActivePinia, createPinia } from 'pinia'
import CreateWorkspaceFromImageInstanceDialog from './CreateWorkspaceFromImageInstanceDialog.vue'
import WorkspaceDraftAccess from './WorkspaceDraftAccess.vue'
import { Dialog } from '@/components/ui/dialog'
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

// A successful clone closes the dialog, whose form resets after a timer; the
// unmount stops it, so it never fires once the test environment is gone.
enableAutoUnmount(afterEach)

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  mocks.clone.mockResolvedValue('new-workspace')
})

function mountDialog() {
  return mount(CreateWorkspaceFromImageInstanceDialog, {
    props: { imageInstance, capturedImageId: 'image-1' },
    global: { stubs },
  })
}

/** Open the dialog and fill its form the way a user does. */
async function fillForm(
  wrapper: VueWrapper,
  form: { name: string; selectionValid: boolean; pluginIds?: string[]; credentialIds?: string[] },
): Promise<void> {
  wrapper.findComponent(Dialog).vm.$emit('update:open', true)
  await wrapper.get('input[placeholder="e.g. feature-x"]').setValue(form.name)
  const access = wrapper.findComponent(WorkspaceDraftAccess)
  if (form.pluginIds) access.vm.$emit('update:pluginIds', form.pluginIds)
  if (form.credentialIds) access.vm.$emit('update:credentialIds', form.credentialIds)
  access.vm.$emit('validity-change', form.selectionValid)
  await flushPromises()
}

async function submit(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('form').trigger('submit')
  await flushPromises()
}

describe('CreateWorkspaceFromImageInstanceDialog', () => {
  it('submits selected plugin and credential IDs to the versioned image API without inheriting associations from the captured workspace', async () => {
    const wrapper = mountDialog()
    await fillForm(wrapper, {
      name: 'Image clone',
      selectionValid: true,
      pluginIds: ['plugin-1'],
      credentialIds: ['credential-1'],
    })
    await submit(wrapper)
    expect(mocks.clone).toHaveBeenCalledWith('image-1', {
      name: 'Image clone',
      credential_ids: ['credential-1'],
      plugin_ids: ['plugin-1'],
    })
    expect(mocks.push).toHaveBeenCalledWith('/workspaces/new-workspace')
  })

  it('does not dispatch clone creation while required dependencies are missing', async () => {
    const wrapper = mountDialog()
    await fillForm(wrapper, { name: 'Blocked clone', selectionValid: false })
    await submit(wrapper)
    expect(mocks.clone).not.toHaveBeenCalled()
  })
})
