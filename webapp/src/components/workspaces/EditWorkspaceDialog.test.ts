import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import EditWorkspaceDialog from './EditWorkspaceDialog.vue'
import WorkspacePluginCredentialSelection from './WorkspacePluginCredentialSelection.vue'
import WorkspaceResourcesSection from './WorkspaceResourcesSection.vue'
import WorkspaceSharingField from './WorkspaceSharingField.vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

const mocks = vi.hoisted(() => ({
  routerPush: vi.fn(),
  fetchCredentials: vi.fn(),
  fetchRunners: vi.fn(),
  updateWorkspace: vi.fn(),
  fetchWorkspaceDetail: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  auth: { user: { id: 1 }, activeOrganizationId: 'org-1', initialized: true },
  runner: null as Record<string, unknown> | null,
}))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: mocks.routerPush }) }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => mocks.auth }))
vi.mock('@/stores/credentials', () => ({
  useCredentialStore: () => ({
    credentials: [],
    error: null,
    loading: false,
    fetchCredentials: mocks.fetchCredentials,
    servicesLoaded: true,
    fetchServices: vi.fn(),
  }),
}))
vi.mock('@/stores/workspaces', () => ({
  useWorkspaceStore: () => ({
    isWorkspaceTransitioning: () => false,
    updateWorkspace: mocks.updateWorkspace,
    fetchWorkspaceDetail: mocks.fetchWorkspaceDetail,
  }),
}))
vi.mock('@/stores/runners', () => ({
  useRunnerStore: () => ({
    runners: [],
    runnerById: () => mocks.runner,
    fetchRunners: mocks.fetchRunners,
  }),
}))
vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({
    success: mocks.success,
    error: mocks.error,
    warning: mocks.warning,
  }),
}))
vi.mock('@/stores/plugins', () => ({
  usePluginStore: () => ({
    plugins: [],
    loading: false,
    error: null,
    loadedOrgId: 'org-1',
    clear: vi.fn(),
    reload: vi.fn(() => Promise.resolve(undefined)),
  }),
}))
vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const selectionStub = {
  template: '<div data-testid="selection" />',
  props: ['pluginIds', 'credentialIds'],
}
function makeWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return buildWorkspace({
    qemu_disk_size_gb: 50,
    last_activity_at: '2026-01-01',
    created_at: '2026-01-01',
    updated_at: '2026-01-01',
    credential_ids: ['cred-1'],
    plugin_ids: ['plugin-1'],
    credentials_present: true,
    ...overrides,
  })
}
function mountDialog(
  workspace = makeWorkspace(),
  resumeDraftId?: string,
  options: { focusDisk?: boolean } = {},
) {
  setActivePinia(createPinia())
  const wrapper = mount(EditWorkspaceDialog, {
    props: { workspace, ...(resumeDraftId === undefined ? {} : { resumeDraftId }), ...options },
    ...(options.focusDisk ? { attachTo: document.body } : {}),
    global: {
      stubs: {
        WorkspacePluginCredentialSelection: selectionStub,
        ...dialogStubs,
      },
    },
  })
  return wrapper
}

type ResourceModel = 'vcpus' | 'memoryMb' | 'diskSizeGb' | 'desktopWidth' | 'desktopHeight'

/** Report a resource value from the resources section, as its inputs do. */
async function setResource(
  wrapper: VueWrapper,
  model: ResourceModel,
  value: number,
): Promise<void> {
  const section = wrapper.findComponent(WorkspaceResourcesSection)
  switch (model) {
    case 'vcpus':
      section.vm.$emit('update:vcpus', value)
      break
    case 'memoryMb':
      section.vm.$emit('update:memoryMb', value)
      break
    case 'diskSizeGb':
      section.vm.$emit('update:diskSizeGb', value)
      break
    case 'desktopWidth':
      section.vm.$emit('update:desktopWidth', value)
      break
    case 'desktopHeight':
      section.vm.$emit('update:desktopHeight', value)
      break
  }
  await nextTick()
}

function selection(wrapper: VueWrapper) {
  return wrapper.findComponent(WorkspacePluginCredentialSelection)
}

/** The plugin and credential selection reports whether its choice is complete. */
async function reportSelectionValid(wrapper: VueWrapper, valid: boolean): Promise<void> {
  selection(wrapper).vm.$emit('validityChange', valid)
  await nextTick()
}

async function save(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('#edit-workspace-form').trigger('submit')
  await flushPromises()
}

/** The last open state the dialog reported through `v-model:open`. */
function lastOpen(wrapper: VueWrapper): boolean | undefined {
  const reported = wrapper.emitted<[boolean]>('update:open') ?? []
  return reported[reported.length - 1]?.[0]
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.fetchCredentials.mockResolvedValue(undefined)
  mocks.fetchRunners.mockResolvedValue(undefined)
  mocks.fetchWorkspaceDetail.mockResolvedValue(undefined)
  mocks.updateWorkspace.mockResolvedValue(true)
  mocks.runner = {
    qemu_default_vcpus: 2,
    qemu_default_memory_mb: 4096,
    qemu_default_disk_size_gb: 50,
    qemu_min_vcpus: 1,
    qemu_max_vcpus: 8,
    qemu_min_memory_mb: 1024,
    qemu_max_memory_mb: 16384,
    qemu_min_disk_size_gb: 20,
    qemu_max_disk_size_gb: 200,
  }
})

describe('EditWorkspaceDialog single-patch workspace configuration', () => {
  it.each([
    ['F061', 'vcpus', 0],
    ['F062', 'vcpus', 9],
    ['F063', 'vcpus', 1.5],
    ['F064', 'vcpus', Number.NaN],
    ['F065', 'memoryMb', 512],
    ['F066', 'memoryMb', 16385],
    ['F067', 'memoryMb', 4096.5],
    ['F068', 'diskSizeGb', 19],
    ['F069', 'diskSizeGb', 201],
    ['F070', 'diskSizeGb', 50.5],
    ['F071', 'desktopWidth', 1921],
    ['F072', 'desktopHeight', 1081],
  ] as const)('%s rejects invalid %s=%s before any PATCH', async (_id, field, value) => {
    const wrapper = mountDialog()
    await wrapper.vm.show()
    await reportSelectionValid(wrapper, true)
    await setResource(wrapper, field, value)
    expect(wrapper.get('[data-testid="edit-workspace-save"]').attributes('disabled')).toBeDefined()
    await save(wrapper)
    expect(mocks.updateWorkspace).not.toHaveBeenCalled()
    expect(lastOpen(wrapper)).toBe(true)
    wrapper.unmount()
  })
  it('restores persisted plugin IDs and sends one final PATCH containing credentials, plugins and resource fields', async () => {
    const wrapper = mountDialog()
    await wrapper.vm.show()
    expect(selection(wrapper).props('pluginIds')).toEqual(['plugin-1'])
    await reportSelectionValid(wrapper, true)
    await wrapper.get('#edit-workspace-name').setValue('Renamed')
    selection(wrapper).vm.$emit('update:pluginIds', ['plugin-1', 'plugin-2'])
    selection(wrapper).vm.$emit('update:credentialIds', ['cred-2'])
    await setResource(wrapper, 'memoryMb', 8192)
    await setResource(wrapper, 'desktopWidth', 1280)
    await setResource(wrapper, 'desktopHeight', 720)
    await save(wrapper)
    expect(mocks.updateWorkspace).toHaveBeenCalledTimes(1)
    expect(mocks.updateWorkspace).toHaveBeenCalledWith('workspace-1', {
      name: 'Renamed',
      credential_ids: ['cred-2'],
      plugin_ids: ['plugin-1', 'plugin-2'],
      qemu_memory_mb: 8192,
      desktop_width: 1280,
      desktop_height: 720,
    })
    expect(lastOpen(wrapper)).toBe(false)
  })

  it('submits no patch while shared selector has unsatisfied required dependencies', async () => {
    const wrapper = mountDialog()
    await wrapper.vm.show()
    await reportSelectionValid(wrapper, false)
    await save(wrapper)
    expect(mocks.updateWorkspace).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="edit-workspace-save"]').attributes('disabled')).toBeDefined()
  })

  it('keeps the edit dialog open when the single backend update fails', async () => {
    mocks.updateWorkspace.mockResolvedValue(false)
    const wrapper = mountDialog()
    await wrapper.vm.show()
    await reportSelectionValid(wrapper, true)
    await wrapper.get('#edit-workspace-name').setValue('Failed update')
    await save(wrapper)
    expect(mocks.updateWorkspace).toHaveBeenCalledTimes(1)
    expect(lastOpen(wrapper)).toBe(true)
  })
})

describe('EditWorkspaceDialog sharing', () => {
  it('lets the owner share the workspace with the organization', async () => {
    const wrapper = mountDialog()
    await wrapper.vm.show()
    await reportSelectionValid(wrapper, true)
    const field = wrapper.getComponent(WorkspaceSharingField)
    expect(field.props('modelValue')).toBe('private')
    field.vm.$emit('update:modelValue', 'use')
    await nextTick()
    await save(wrapper)
    expect(mocks.updateWorkspace).toHaveBeenCalledWith('workspace-1', {
      name: 'Workspace',
      credential_ids: ['cred-1'],
      plugin_ids: ['plugin-1'],
      sharing: 'use',
    })
  })

  it('gives members who manage it the name and resources only', async () => {
    const wrapper = mountDialog(
      makeWorkspace({ access: 'manage', sharing: 'manage', credential_ids: [], plugin_ids: [] }),
    )
    await wrapper.vm.show()
    expect(wrapper.findComponent(WorkspaceSharingField).exists()).toBe(false)
    expect(wrapper.find('[data-testid="edit-workspace-access"]').exists()).toBe(false)
    expect(selection(wrapper).exists()).toBe(false)
    await wrapper.get('#edit-workspace-name').setValue('Renamed')
    await save(wrapper)
    expect(mocks.updateWorkspace).toHaveBeenCalledWith('workspace-1', { name: 'Renamed' })
  })
})

describe('EditWorkspaceDialog Plugins & Credentials page', () => {
  function saveButton(wrapper: VueWrapper) {
    return wrapper.get('[data-testid="edit-workspace-save"]')
  }

  it('enables Save only for changes and warns that resources restart a running workspace', async () => {
    const wrapper = mountDialog()
    await wrapper.vm.show()
    await reportSelectionValid(wrapper, true)
    expect(saveButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="edit-workspace-restart-hint"]').exists()).toBe(false)
    await save(wrapper)
    expect(mocks.updateWorkspace).not.toHaveBeenCalled()

    await setResource(wrapper, 'vcpus', 4)
    expect(saveButton(wrapper).attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-testid="edit-workspace-restart-hint"]').text()).toContain(
      'Saving restarts the workspace.',
    )
  })
})
