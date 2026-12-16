import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ImageDefinitionsTab from './ImageDefinitionsTab.vue'
import { type ImageDefinition } from '@opencuria/client/types/images'
import { type Runner } from '@opencuria/client/types/runners'
import * as workspacesApi from '@/services/workspaces.api'
import * as runnersApi from '@/services/runners.api'
import { ApiRequestError } from '@opencuria/client/api'
import {
  buildImageDefinition,
  buildListedRunnerBuild,
  buildRunnerBuild,
} from '@opencuria/client/types/images.fixtures'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'
import { buttonNamed } from '@/components/queries.fixtures'

const auth = vi.hoisted(() => ({ isAdmin: true, isInstanceAdmin: false }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

vi.mock('@/services/workspaces.api', () => ({
  listImageDefinitions: vi.fn(),
  listRunnerImageBuilds: vi.fn(),
  createImageDefinition: vi.fn(),
  updateImageDefinition: vi.fn(),
  duplicateImageDefinition: vi.fn(),
  activateImageDefinition: vi.fn(),
  createRunnerImageBuild: vi.fn(),
  updateRunnerImageBuild: vi.fn(),
  getRunnerImageBuildLog: vi.fn(),
}))

vi.mock('@/services/runners.api', () => ({ listRunners: vi.fn() }))

// Inline menus keep secondary actions testable without portals.
vi.mock('@/components/ui/dropdown-menu', () => ({
  DropdownMenu: { template: '<div><slot /></div>' },
  DropdownMenuTrigger: { template: '<span><slot /></span>' },
  DropdownMenuContent: { template: '<div role="menu"><slot /></div>' },
  DropdownMenuSeparator: { template: '<hr />' },
  DropdownMenuItem: defineComponent({
    emits: ['select'],
    template: '<button role="menuitem" @click="$emit(\'select\')"><slot /></button>',
  }),
}))

const dialogStubs = {
  Dialog: { props: ['open'], template: '<div v-if="open"><slot /></div>' },
  ...Object.fromEntries(
    [
      'DialogContent',
      'DialogHeader',
      'DialogTitle',
      'DialogDescription',
      'DialogBody',
      'DialogFooter',
    ].map((name) => [name, { template: '<div><slot /></div>' }]),
  ),
  ImageDeletionDialog: { props: ['target', 'name'], template: '<div />' },
}

const listImageDefinitions = vi.mocked(workspacesApi.listImageDefinitions)
const listRunnerImageBuilds = vi.mocked(workspacesApi.listRunnerImageBuilds)
const createRunnerImageBuild = vi.mocked(workspacesApi.createRunnerImageBuild)
const updateImageDefinition = vi.mocked(workspacesApi.updateImageDefinition)
const listRunners = vi.mocked(runnersApi.listRunners)

function makeDefinition(overrides: Partial<ImageDefinition> = {}): ImageDefinition {
  return buildImageDefinition({
    id: 'def-1',
    organization_id: 'org-1',
    name: 'Python Base',
    description: 'Dev image',
    runner_build_summary: {
      active: 2,
      building: 1,
      failed: 0,
      inactive: 0,
      removing: 0,
    },
    created_at: '2026-09-05T00:00:00Z',
    updated_at: '2026-09-05T00:00:00Z',
    ...overrides,
  })
}

function makeRunner(overrides: Partial<Runner> = {}): Runner {
  return buildRunner({
    name: 'edge-1',
    qemu_max_memory_mb: 8192,
    qemu_min_disk_size_gb: 20,
    qemu_default_disk_size_gb: 50,
    connected_at: null,
    created_at: '2026-09-05T00:00:00Z',
    updated_at: '2026-09-05T00:00:00Z',
    ...overrides,
  })
}

const BUILD = {
  id: 'build-1',
  image_definition_id: 'def-1',
  runner_id: 'runner-1',
  status: 'active',
  created_at: '2026-09-05T00:00:00Z',
  updated_at: '2026-09-05T00:00:00Z',
}

async function mountTab() {
  const wrapper = mount(ImageDefinitionsTab, { global: { stubs: dialogStubs } })
  await flushPromises()
  return wrapper
}

async function expand(wrapper: Awaited<ReturnType<typeof mountTab>>) {
  await wrapper.get('[data-testid="image-definition-toggle"]').trigger('click')
  await flushPromises()
}

describe('ImageDefinitionsTab', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    auth.isAdmin = true
    auth.isInstanceAdmin = false
    listImageDefinitions.mockResolvedValue([
      makeDefinition(),
      makeDefinition({ id: 'gone', name: 'Deleted Recipe', status: 'deleted' }),
    ])
    listRunnerImageBuilds.mockResolvedValue([])
    listRunners.mockResolvedValue([makeRunner()])
  })

  it('offers only Build for a runner without an image and starts the build', async () => {
    createRunnerImageBuild.mockResolvedValue(buildRunnerBuild({ ...BUILD, status: 'pending' }))
    const wrapper = await mountTab()
    await expand(wrapper)

    const row = wrapper.get('[data-testid="image-runner-row"]')
    expect(row.text()).toContain('edge-1')
    expect(row.text()).toContain('Not built')
    expect(row.findAll('button').map((button) => button.text())).toEqual(['Build'])

    await row.get('[data-testid="image-runner-build"]').trigger('click')
    await flushPromises()
    expect(createRunnerImageBuild).toHaveBeenCalledWith('def-1', {
      runner_id: 'runner-1',
      activate: true,
    })
  })

  it('shows a failed action and keeps the runner usable', async () => {
    createRunnerImageBuild.mockRejectedValue(new Error('Runner is offline'))
    const wrapper = await mountTab()
    await expand(wrapper)

    await wrapper.get('[data-testid="image-runner-build"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('Runner is offline')
    expect(buttonNamed(wrapper, 'Build').attributes('disabled')).toBeUndefined()
  })

  it('keeps the editor open with the error when a built image would change its OS', async () => {
    updateImageDefinition.mockRejectedValue(
      new ApiRequestError(
        409,
        'The operating system of a built image cannot change',
        'image_os_immutable',
      ),
    )
    const wrapper = await mountTab()

    await wrapper.get('[data-testid="image-definition-edit"]').trigger('click')
    await flushPromises()
    await wrapper.get('#image-definition-form').trigger('submit')
    await flushPromises()

    expect(updateImageDefinition).toHaveBeenCalledWith(
      'def-1',
      expect.objectContaining({ base_distro: 'ubuntu:24.04' }),
    )
    expect(wrapper.find('#image-definition-form').exists()).toBe(true)
    expect(wrapper.get('[role="alert"]').text()).toBe(
      'The operating system of a built image cannot change',
    )
  })

  it('shows members the states but no create, build or definition actions', async () => {
    auth.isAdmin = false
    listRunnerImageBuilds.mockResolvedValue([
      buildListedRunnerBuild({ ...BUILD, status: 'failed' }),
    ])
    const wrapper = await mountTab()

    expect(wrapper.find('[data-testid="image-definition-create"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="image-definition-menu"]').exists()).toBe(false)

    await expand(wrapper)
    const row = wrapper.get('[data-testid="image-runner-row"]')
    expect(row.text()).toContain('Failed')
    expect(row.find('[data-testid="image-runner-retry"]').exists()).toBe(false)
    expect(row.findAll('[role="menuitem"]').map((item) => item.text())).toEqual(['Build log'])
  })

  it('leaves builds of a global recipe on an instance runner to instance admins', async () => {
    listImageDefinitions.mockResolvedValue([
      makeDefinition({ organization_id: null, is_standard: true }),
    ])
    listRunners.mockResolvedValue([
      makeRunner(),
      makeRunner({ id: 'shared', name: 'shared-1', organization_id: null }),
    ])
    listRunnerImageBuilds.mockResolvedValue([
      buildListedRunnerBuild({ ...BUILD, status: 'failed' }),
      buildListedRunnerBuild({ ...BUILD, id: 'build-2', runner_id: 'shared', status: 'failed' }),
    ])
    const wrapper = await mountTab()
    await expand(wrapper)

    const [own, shared] = wrapper.findAll('[data-testid="image-runner-row"]')
    expect(own?.find('[data-testid="image-runner-retry"]').exists()).toBe(true)
    expect(shared?.text()).toContain('Instance')
    expect(shared?.find('[data-testid="image-runner-retry"]').exists()).toBe(false)
    expect(shared?.findAll('[role="menuitem"]').map((item) => item.text())).toEqual(['Build log'])

    auth.isInstanceAdmin = true
    const managed = await mountTab()
    await expand(managed)
    const sharedManaged = managed.findAll('[data-testid="image-runner-row"]')[1]
    expect(sharedManaged?.find('[data-testid="image-runner-retry"]').exists()).toBe(true)
  })
})
