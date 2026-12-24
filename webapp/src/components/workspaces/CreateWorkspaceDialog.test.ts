import { nextTick } from 'vue'
import { enableAutoUnmount, flushPromises, mount, shallowMount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import CreateWorkspaceDialog from './CreateWorkspaceDialog.vue'
import { OPEN_SETTINGS_EVENT } from '@/lib/settingsTabs'
import { saveWorkspaceDraft } from '@/lib/workspaceDraft'
import { nth } from '@/components/queries.fixtures'
import type { ComponentPublicInstance } from 'vue'
import type { VueWrapper } from '@vue/test-utils'

/** The dialog's setup state these white-box tests drive. */
type DialogState = ComponentPublicInstance & {
  open: boolean
  name: string
  selectedCredentialIds: string[]
  selectedPluginIds: string[]
  runnerId: string
  qemuMemoryMb: number
  selectedImageValue: string
  pluginSelectionValid: boolean
  handleSubmit: () => Promise<void>
}

// A dialog left mounted re-renders when its loads settle, also after the
// file's environment is gone (a late `v-model` hook then warns).
enableAutoUnmount(afterEach)

function dialogState(wrapper: VueWrapper): DialogState {
  return wrapper.vm as DialogState
}

const routerPush = vi.fn()
const fetchCredentials = vi.fn()
const fetchRunners = vi.fn()
const fetchCapturedImages = vi.fn()
const fetchImageDefinitionsWithBuilds = vi.fn()
const createWorkspace = vi.fn()
const createWorkspaceFromCapturedImage = vi.fn()

const credentialStore = {
  credentials: [
    {
      id: 'cred-1',
      name: 'GitHub Token',
      service_id: 'service-github',
      credential_type: 'env_var',
      env_var_name: 'GITHUB_TOKEN',
    },
  ],
  fetchCredentials,
}

const runnerStore = {
  runners: [
    {
      id: 'runner-1',
      name: 'Runner 1',
      status: 'online',
      organization_id: 'org-1',
      connected_at: null,
      disconnected_at: null,
      qemu_min_vcpus: 1,
      qemu_max_vcpus: 8,
      qemu_default_vcpus: 2,
      qemu_min_memory_mb: 1024,
      qemu_max_memory_mb: 16384,
      qemu_default_memory_mb: 4096,
      qemu_min_disk_size_gb: 20,
      qemu_max_disk_size_gb: 200,
      qemu_default_disk_size_gb: 50,
      qemu_max_active_vcpus: null,
      qemu_max_active_memory_mb: null,
      qemu_max_active_disk_size_gb: null,
      created_at: '2026-04-01T10:00:00.000Z',
      updated_at: '2026-04-01T10:00:00.000Z',
    },
  ],
  get onlineRunners() {
    return this.runners.filter((runner) => runner.status === 'online')
  },
  fetchRunners,
}

const workspaceStore = {
  workspaces: [],
  createWorkspace,
}

const imageStore = {
  capturedImages: [
    {
      id: 'image-line-1',
      name: 'Captured Workspace',
      status: 'active',
      latest_id: 'captured-image-1',
      latest_version: 1,
      runner_online: true,
      versions: [
        {
          id: 'captured-image-1',
          source_workspace_id: 'workspace-1',
          runner_ref: 'instance-1',
          name: 'Captured Workspace',
          size_bytes: 123,
          status: 'ready',
          kind: 'captured',
          source_runner_id: 'runner-1',
          source_runner_online: true,
          created_at: '2026-04-01T10:00:00.000Z',
          created_by_id: 1,
        },
      ],
    },
  ],
  imageDefinitions: [] as Record<string, unknown>[],
  runnerBuildsByDefinition: {} as Record<string, Record<string, unknown>[]>,
  fetchCapturedImages,
  fetchImageDefinitionsWithBuilds,
  createWorkspaceFromCapturedImage,
}

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: routerPush }),
  useRoute: () => ({ path: '/', query: {} }),
}))

vi.mock('@/stores/credentials', () => ({
  useCredentialStore: () => credentialStore,
}))

vi.mock('@/stores/runners', () => ({
  useRunnerStore: () => runnerStore,
}))

vi.mock('@/stores/workspaces', () => ({
  useWorkspaceStore: () => workspaceStore,
}))

vi.mock('@/stores/images', () => ({
  useImageStore: () => imageStore,
}))
const authStore = {
  user: { id: 1 },
  activeOrganizationId: 'org-1',
  initialized: true,
  isAdmin: false,
}
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => authStore,
}))
vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({
    error: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  }),
}))

describe('CreateWorkspaceDialog', () => {
  beforeEach(() => {
    routerPush.mockReset()
    fetchCredentials.mockReset()
    fetchRunners.mockReset()
    fetchCapturedImages.mockReset()
    fetchImageDefinitionsWithBuilds.mockReset()
    createWorkspace.mockReset()
    createWorkspaceFromCapturedImage.mockReset()
    createWorkspace.mockResolvedValue(true)
  })

  it('restores a create configuration into a newly mounted dialog after the credentials redirect', async () => {
    const saved = saveWorkspaceDraft(
      {
        mode: 'create',
        name: 'Restored configuration',
        credentialIds: ['cred-1'],
        pluginIds: ['plugin-1'],
        runnerId: 'runner-1',
        qemuVcpus: 3,
        qemuMemoryMb: 8192,
        qemuDiskSizeGb: 75,
        imageValue: 'captured:captured-image-1',
      },
      { userId: 1, organizationId: 'org-1' },
      '/workspaces',
    )
    const wrapper = shallowMount(CreateWorkspaceDialog, { props: { resumeDraftId: saved.id } })
    await nextTick()
    const vm = dialogState(wrapper)
    expect(vm.open).toBe(true)
    expect(vm.name).toBe('Restored configuration')
    expect(vm.selectedCredentialIds).toEqual(['cred-1'])
    expect(vm.selectedPluginIds).toEqual(['plugin-1'])
    expect(vm.runnerId).toBe('runner-1')
    expect(vm.qemuMemoryMb).toBe(8192)
    expect(vm.selectedImageValue).toBe('captured:captured-image-1')
  })

  it('creates with the image runner defaults when resources are left untouched', async () => {
    const runner = nth(runnerStore.runners, 0)
    const original = { ...runner }
    Object.assign(runner, {
      qemu_max_vcpus: 4,
      qemu_default_vcpus: 1,
      qemu_max_memory_mb: 8192,
      qemu_default_memory_mb: 1024,
      qemu_max_disk_size_gb: 100,
      qemu_default_disk_size_gb: 20,
    })
    imageStore.imageDefinitions = [
      { id: 'definition-1', name: 'Ubuntu', is_active: true, status: 'active' },
    ]
    imageStore.runnerBuildsByDefinition = {
      'definition-1': [
        {
          id: 'build-1',
          image_definition_id: 'definition-1',
          runner_id: 'runner-1',
          image_instance_id: 'instance-1',
          status: 'active',
        },
      ],
    }
    try {
      const wrapper = shallowMount(CreateWorkspaceDialog)
      const vm = dialogState(wrapper)
      vm.open = true
      vm.name = 'Small runner'
      vm.pluginSelectionValid = true
      await nextTick()

      await vm.handleSubmit()

      expect(createWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({
          runner_id: 'runner-1',
          image_id: 'instance-1',
          qemu_vcpus: 1,
          qemu_memory_mb: 1024,
          qemu_disk_size_gb: 20,
        }),
      )
      // Users clone repositories themselves; creation sends none.
      expect(createWorkspace.mock.calls[0]?.[0]).not.toHaveProperty('repos')
    } finally {
      Object.assign(runner, original)
      imageStore.imageDefinitions = []
      imageStore.runnerBuildsByDefinition = {}
    }
  })
})

describe('CreateWorkspaceDialog with a Windows image', () => {
  const slot = { template: '<div><slot /></div>' }
  const stubs = {
    Dialog: slot,
    DialogTrigger: slot,
    DialogContent: slot,
    DialogHeader: slot,
    DialogTitle: slot,
    DialogDescription: slot,
    DialogBody: slot,
    DialogFooter: slot,
    WorkspacePluginCredentialSelection: true,
    Select: slot,
    SelectTrigger: slot,
    SelectValue: slot,
    SelectContent: slot,
    SelectItem: { props: ['value'], template: '<div role="option"><slot /></div>' },
    SelectLabel: slot,
  }

  beforeEach(() => {
    vi.clearAllMocks()
    createWorkspace.mockResolvedValue(true)
    imageStore.imageDefinitions = [
      {
        id: 'windows',
        name: 'Windows 11',
        is_active: true,
        status: 'active',
        guest_os: 'windows',
        minimums: { vcpus: 2, memory_mb: 4096, disk_size_gb: 64 },
      },
    ]
    imageStore.runnerBuildsByDefinition = {
      windows: [
        {
          id: 'build-windows',
          image_definition_id: 'windows',
          runner_id: 'runner-1',
          image_instance_id: 'instance-windows',
          status: 'active',
        },
      ],
    }
  })

  afterEach(() => {
    imageStore.imageDefinitions = []
    imageStore.runnerBuildsByDefinition = {}
  })

  it('labels Windows images and raises untouched resources to their minimums', async () => {
    const runner = nth(runnerStore.runners, 0)
    const original = { ...runner }
    Object.assign(runner, { qemu_default_vcpus: 1, qemu_default_memory_mb: 2048 })
    try {
      const wrapper = mount(CreateWorkspaceDialog, {
        props: { hideTrigger: true },
        global: { stubs },
      })
      await flushPromises()
      const vm = dialogState(wrapper)
      vm.open = true
      vm.name = 'Windows box'
      vm.pluginSelectionValid = true
      await flushPromises()

      const options = wrapper.findAll('[role="option"]').map((option) => option.text())
      expect(options).toContain('● Windows 11 Windows')
      expect(options).toContain('○ Captured Workspace · v1')

      await vm.handleSubmit()

      expect(createWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({
          image_id: 'instance-windows',
          qemu_vcpus: 2,
          qemu_memory_mb: 4096,
          qemu_disk_size_gb: 64,
        }),
      )
    } finally {
      Object.assign(runner, original)
    }
  })
})

describe('CreateWorkspaceDialog without a workspace image', () => {
  const slot = { template: '<div><slot /></div>' }
  const stubs = {
    Dialog: slot,
    DialogTrigger: slot,
    DialogContent: slot,
    DialogHeader: slot,
    DialogTitle: slot,
    DialogDescription: slot,
    DialogBody: slot,
    DialogFooter: slot,
    WorkspacePluginCredentialSelection: true,
    Select: slot,
    SelectTrigger: slot,
    SelectValue: slot,
    SelectContent: slot,
    SelectItem: slot,
    SelectLabel: slot,
  }
  const capturedImages = imageStore.capturedImages
  const runner = nth(runnerStore.runners, 0)

  async function openDialog(props: Record<string, unknown> = {}) {
    const wrapper = mount(CreateWorkspaceDialog, {
      props: { hideTrigger: true, ...props },
      global: { stubs },
    })
    await flushPromises()
    dialogState(wrapper).open = true
    await flushPromises()
    return wrapper
  }

  beforeEach(() => {
    vi.clearAllMocks()
    imageStore.capturedImages = []
    imageStore.imageDefinitions = []
    imageStore.runnerBuildsByDefinition = {}
    authStore.isAdmin = false
  })

  afterEach(() => {
    imageStore.capturedImages = capturedImages
    Object.assign(imageStore, { definitionsError: null })
    runner.status = 'online'
    authStore.isAdmin = false
  })

  it('asks for its lists once the pointer reaches the button, not while the page loads', async () => {
    const wrapper = mount(CreateWorkspaceDialog, {
      global: { stubs: { ...stubs, DialogTrigger: false, Dialog: false, DialogContent: true } },
    })
    await flushPromises()
    expect(fetchImageDefinitionsWithBuilds).not.toHaveBeenCalled()

    await wrapper.get('button').trigger('pointerenter')
    await flushPromises()
    await wrapper.get('button').trigger('pointerenter')
    expect(fetchImageDefinitionsWithBuilds).toHaveBeenCalledTimes(1)
    expect(fetchRunners).toHaveBeenCalledTimes(1)
  })

  it('explains the wait to members instead of showing a form that cannot be sent', async () => {
    const wrapper = await openDialog()
    const notice = wrapper.get('[data-testid="create-workspace-no-image"]')
    expect(notice.text()).toContain('as soon as an image is ready')
    expect(notice.text()).not.toMatch(/runner|admin|settings/i)
    expect(wrapper.find('[data-testid="create-workspace-image-setup"]').exists()).toBe(false)
    expect(wrapper.find('#create-workspace-form').exists()).toBe(false)
    expect(wrapper.find('button[type="submit"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Close')
  })

  it.each([
    ['online', 'image-definitions', 'Open image definitions'],
    ['offline', 'runners', 'Open runners'],
  ])('sends admins with a %s runner to %s', async (status, tab, label) => {
    authStore.isAdmin = true
    runner.status = status
    const listener = vi.fn()
    window.addEventListener(OPEN_SETTINGS_EVENT, listener)
    const wrapper = await openDialog()
    const action = wrapper.get('[data-testid="create-workspace-image-setup"]')
    expect(action.text()).toBe(label)
    await action.trigger('click')
    expect((nth(listener.mock.calls, 0)[0] as CustomEvent).detail).toEqual({ tab })
    expect(dialogState(wrapper).open).toBe(false)
    window.removeEventListener(OPEN_SETTINGS_EVENT, listener)
  })
})
