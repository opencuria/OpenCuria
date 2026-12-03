import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { beforeEach, afterEach, describe, it, expect, vi } from 'vitest'
import type {
  RunnerStorageGeneration,
  RunnerStorageResource,
  RunnerStorageWorkspace,
} from '@opencuria/client/types/runners'
import type { RunnerTopologyNode } from '@/lib/runnerTopology'
import RunnerNodeInspector from './RunnerNodeInspector.vue'
import { buildStorageGeneration } from '@opencuria/client/types/runners.fixtures'
import { present } from '@/components/queries.fixtures'

// Keep Button and Collapsible real; inline menus isolate action gating from portals.
vi.mock('@/components/ui/dropdown-menu', () => ({
  DropdownMenu: { template: '<div><slot /></div>' },
  DropdownMenuTrigger: { template: '<span><slot /></span>' },
  DropdownMenuContent: { template: '<div role="menu"><slot /></div>' },
  DropdownMenuSeparator: { template: '<hr />' },
  DropdownMenuItem: {
    emits: ['select'],
    template: '<button role="menuitem" @click="$emit(\'select\')"><slot /></button>',
  },
}))
const workspace: RunnerStorageWorkspace = {
  id: 'workspace-secret',
  name: 'Pinned workspace',
  owner_id: 'alice',
  owner_label: 'Alice',
  status: 'stopped',
  observed_state: 'unknown',
  base_image_instance_id: 'image-secret',
  pending_base_image_instance_id: null,
  allocated_bytes: null,
  last_activity_at: '2026-10-01',
}
function image(patch: Partial<RunnerStorageGeneration> = {}): RunnerStorageGeneration {
  return buildStorageGeneration({
    id: 'image-secret',
    name: 'Base v2',
    owner_label: 'Admin',

    definition_id: 'definition',
    definition_name: 'Recipe',
    build_job_id: 'assignment',
    generation: 2,
    status: 'ready',
    assignment_status: 'active',
    runner_ref: '/images/private.qcow2',
    size_source: 'unknown',
    origin_type: 'definition_build',
    revision_id: 'revision-secret',
    is_current: true,
    observed_state: 'unknown',
    dependencies: [workspace],
    ...patch,
  })
}
const resource: RunnerStorageResource = {
  physical_id: '/images/private.qcow2',
  kind: 'image',
  managed: true,
  state: 'unknown',
  allocated_bytes: 0,
  logical_bytes: null,
  virtual_bytes: null,
  shared_bytes: null,
  reclaimable_bytes: null,
  aliases: ['private-alias'],
  dependencies: [],
  image_id: 'image-secret',
  workspace: null,
  provenance: 'confirmed',
  filesystem_id: null,
  file_identity: null,
}
let w: VueWrapper
let generation: RunnerStorageGeneration
beforeEach(() => {
  vi.restoreAllMocks()
  generation = image()
})
afterEach(() => {
  document.body.innerHTML = ''
})
// Registered last so it runs first: unmount before the document is emptied.
enableAutoUnmount(afterEach)
function setup(
  nodePatch: Partial<RunnerTopologyNode> = {},
  generations = [generation],
  busy = false,
  viewerId?: string,
) {
  w = mount(RunnerNodeInspector, {
    attachTo: document.body,
    props: {
      node: {
        key: 'stable-key',
        label: 'Base v2',
        column: 2,
        generation,
        ...nodePatch,
      },
      generations,
      busy,
      ...(viewerId === undefined ? {} : { viewerId }),
    },
    global: {
      stubs: {
        RouterLink: {
          props: ['to'],
          template: '<a :href="to" @click.prevent><slot /></a>',
        },
      },
    },
  })
}
function button(text: string) {
  return w.findAll('button').find((b) => b.text().includes(text))
}
describe('selected runner resource inspector', () => {
  it('separates current default, observed state and lifecycle while hiding identifiers until requested', async () => {
    setup({ resource })
    for (const text of [
      'Current default',
      'Observed: unknown',
      'Lifecycle: ready',
      'Pinned workspace',
      'Alice',
      '2026-10-01',
      'Unknown',
      '0 B',
    ])
      expect(w.text()).toContain(text)
    for (const text of [
      'image-secret',
      '/images/private.qcow2',
      'revision-secret',
      'private-alias',
    ])
      expect(w.text()).not.toContain(text)
    expect(present(button('Technical details')).attributes('aria-expanded')).toBe('false')
    await present(button('Technical details')).trigger('click')
    await flushPromises()
    for (const text of [
      'image-secret',
      '/images/private.qcow2',
      'revision-secret',
      'private-alias',
    ])
      expect(w.text()).toContain(text)
    await w.get('[aria-label="Close resource details"]').trigger('click')
    expect(w.emitted('close')).toHaveLength(1)
  })
  it.each(['deleted', 'retired', 'deactivated'])(
    'does not promote a %s assignment or allow assignment-wide actions',
    async (assignment_status) => {
      generation = image({ assignment_status })
      setup()
      expect(w.text()).not.toContain('Current default')
      expect(button('Build new generation')).toBeUndefined()
      expect(button('Delete runner assignment')).toBeUndefined()
      await present(button('Delete this generation')).trigger('click')
      expect(w.emitted('delete')).toEqual([
        [{ target_type: 'image', target_id: 'image-secret' }, 'Base v2'],
      ])
    },
  )
  it('makes deleted generations read-only despite stale current/pending flags', () => {
    generation = image({ status: 'deleted', is_pending: true })
    setup()
    expect(w.text()).toContain('Deleted')
    expect(w.text()).not.toContain('Current default')
    expect(w.text()).not.toContain('Pending attempt')
    expect(button('Build new generation')).toBeUndefined()
    expect(w.find('[aria-label="Image actions"]').exists()).toBe(false)
    expect(w.findAll('[role="menuitem"]')).toHaveLength(0)
  })
  it('ignores pending attempts on another assignment but gates globally busy actions', async () => {
    setup({}, [
      generation,
      image({
        id: 'other',
        build_job_id: 'other-assignment',
        is_pending: true,
        status: 'building',
      }),
    ])
    expect(present(button('Build new generation')).attributes('disabled')).toBeUndefined()
    await w.setProps({ busy: true })
    expect(present(button('Build new generation')).attributes('disabled')).toBeDefined()
    expect(w.get('[aria-label="Image actions"]').attributes('disabled')).toBeDefined()
    await present(button('Build new generation')).trigger('click')
    expect(w.emitted('rebuild')).toBeUndefined()
  })
  it('never invents recipe or revision information for independent captures', async () => {
    generation = image({
      origin_type: 'workspace_capture',
      is_current: false,
      generation: null,
      revision_id: null,
      definition_id: null,
      definition_name: null,
      build_job_id: null,
    })
    setup()
    await present(button('Technical details')).trigger('click')
    await flushPromises()
    expect(w.text()).toContain('Capture')
    for (const text of [
      'History',
      'Revision',
      'Definition',
      'Build new generation',
      'Delete runner assignment',
    ])
      expect(w.text()).not.toContain(text)
  })
})
