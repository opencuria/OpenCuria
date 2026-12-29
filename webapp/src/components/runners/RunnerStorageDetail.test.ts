import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { beforeEach, afterEach, describe, it, expect, vi } from 'vitest'
import { ref } from 'vue'
import type {
  Runner,
  RunnerStorage,
  RunnerStorageGeneration,
  RunnerStorageResource,
  DeletionRequest,
} from '@opencuria/client/types/runners'
import RunnerStorageDetail from './RunnerStorageDetail.vue'
import RunnerDependencyMap from './RunnerDependencyMap.vue'
import { buildRunnerTopology } from '@/lib/runnerTopology'
import {
  buildRunner,
  buildStorageGeneration,
  buildStorageRuntime,
} from '@opencuria/client/types/runners.fixtures'
import { nth, present } from '@/components/queries.fixtures'

const state = vi.hoisted(() => ({
  load: vi.fn(),
  refresh: vi.fn(),
  rebuild: vi.fn(),
  cancel: vi.fn(),
  auth: { isAdmin: true, isInstanceAdmin: false },
}))
const data = ref<RunnerStorage | null>(null)
const deletions = ref<DeletionRequest[]>([])
const error = ref('')
const loading = ref(false)
const refreshPending = ref(false)
vi.mock('@/composables/useRunnerStorage', async (original) => ({
  ...(await original<object>()),
  useRunnerStorage: () => ({
    data,
    deletions,
    error,
    loading,
    refreshPending,
    load: state.load,
    refresh: state.refresh,
  }),
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => state.auth }))
vi.mock('@/services/workspaces.api', () => ({ updateRunnerImageBuild: state.rebuild }))
vi.mock('@/services/runnerStorage.api', () => ({ cancelDeletion: state.cancel }))
vi.mock('./RunnerResourceOverview.vue', () => ({
  default: { template: '<section aria-label="Resource overview">Resource overview</section>' },
}))
vi.mock('./RunnerDependencyMap.vue', () => ({
  default: {
    props: ['runtimes', 'generations', 'selectedKey', 'topology'],
    emits: ['select'],
    template: '<section aria-label="Dependency map">Dependency map</section>',
  },
}))
vi.mock('./RunnerOperationsPanel.vue', () => ({ default: { template: '<div />' } }))
vi.mock('./EditRunnerResourcesDialog.vue', () => ({
  default: { template: '<button>Edit runner resources</button>' },
}))
vi.mock('./RunnerSoftwareSection.vue', () => ({
  default: { props: ['runner'], template: '<p>Software of {{ runner.id }}</p>' },
}))
vi.mock('./RunnerAdminActions.vue', () => ({
  default: { template: '<button data-testid="runner-actions">Runner actions</button>' },
}))
vi.mock('@/components/images/ImageDeletionDialog.vue', () => ({
  default: {
    props: ['target', 'name'],
    emits: ['close', 'requested'],
    template:
      '<section v-if="target" aria-label="Deletion confirmation"><span>{{ target.target_type }}:{{ target.target_id }} · {{ name }}</span><button @click="$emit(\'requested\')">Request deletion</button><button @click="$emit(\'close\')">Close deletion</button></section>',
  },
}))

function generation(patch: Partial<RunnerStorageGeneration> = {}): RunnerStorageGeneration {
  return buildStorageGeneration({
    id: 'current',
    name: 'Base v2',
    owner_label: 'Admin',

    definition_id: 'definition',
    definition_name: 'Recipe',
    build_job_id: 'assignment',
    generation: 2,
    status: 'ready',
    assignment_status: 'active',
    runner_ref: '/images/base.qcow2',
    size_source: 'unknown',
    origin_type: 'definition_build',
    revision_id: 'revision-secret',
    is_current: true,
    observed_state: 'unknown',
    ...patch,
  })
}
function resource(patch: Partial<RunnerStorageResource> = {}): RunnerStorageResource {
  return {
    physical_id: '/images/base.qcow2',
    kind: 'image',
    managed: true,
    state: 'unknown',
    allocated_bytes: 0,
    logical_bytes: null,
    virtual_bytes: null,
    shared_bytes: null,
    reclaimable_bytes: null,
    aliases: [],
    dependencies: [],
    image_id: 'current',
    workspace: null,
    provenance: 'confirmed inventory',
    filesystem_id: null,
    file_identity: null,
    ...patch,
  }
}
const runner: Runner = buildRunner({
  id: 'r',
  status: 'offline',
  qemu_min_memory_mb: 512,
  qemu_max_memory_mb: 8192,
  qemu_default_memory_mb: 2048,
  qemu_min_disk_size_gb: 1,
  qemu_max_disk_size_gb: 100,
  organization_id: 'org',
  connected_at: null,
  created_at: '2026-10-01',
  updated_at: '2026-10-01',
})
let w: VueWrapper
beforeEach(() => {
  vi.resetAllMocks()
  state.auth.isAdmin = true
  state.auth.isInstanceAdmin = false
  error.value = ''
  loading.value = false
  refreshPending.value = false
  deletions.value = []
  data.value = {
    runner_id: 'r',
    runner_online: false,
    latest_complete: false,
    latest_snapshot_id: 4,
    runtimes: [
      buildStorageRuntime({
        fresh: false,
        snapshot_id: 4,
        collected_at: '2026-10-01',
        received_at: '2026-10-01',
        filesystems: [
          {
            filesystem_id: null,
            path: '/images',
            used_bytes: 0,
            capacity_bytes: 0,
            available_bytes: 0,
          },
        ],
        resources: [resource()],
        diagnostics: {
          complete: false,
          errors: ['inspection failed'],
          foreign_resource_count: 3,
          collected_at: '2026-10-01',
        },
      }),
    ],
    generations: [
      generation({
        id: 'old',
        name: 'Base v1',
        generation: 1,
        is_current: false,
        runner_ref: '/images/old',
        dependencies: [
          {
            id: 'ws',
            name: 'Pinned workspace',
            owner_id: 'alice',
            owner_label: 'Alice',
            status: 'stopped',
            observed_state: 'unknown',
            base_image_instance_id: 'old',
            pending_base_image_instance_id: null,
            allocated_bytes: null,
            last_activity_at: '2026-10-01',
          },
        ],
      }),
      generation(),
    ],
    operations: [],
    capture_requests: [],
    activities: [],
  }
})
afterEach(() => {
  document.body.innerHTML = ''
  vi.useRealTimers()
})
// Registered last so it runs first: unmount before the document is emptied.
enableAutoUnmount(afterEach)
async function setup(selectedRunner: Runner = runner) {
  w = mount(RunnerStorageDetail, {
    props: { runner: selectedRunner },
    attachTo: document.body,
    global: {
      stubs: {
        RouterLink: {
          props: ['to'],
          template: '<a :href="to" @click.prevent><slot /></a>',
        },
      },
    },
  })
  await flushPromises()
}
function button(text: string) {
  return w.findAll('button').find((b) => b.text().includes(text))
}
async function tab(name: string) {
  const target = present(w.findAll('[role="tab"]').find((t) => t.text().startsWith(name)))
  await target.trigger('mousedown', { button: 0 })
  await target.trigger('click')
  await flushPromises()
}
async function inspect(name = 'Base v2') {
  await tab('Inventory')
  await w.get(`[aria-label="Inspect image ${name}"]`).trigger('click')
  await flushPromises()
}
async function menu(text: string) {
  await w.get('[aria-label="Image actions"]').trigger('keydown', { key: 'Enter' })
  await flushPromises()
  const item = present(
    [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((el) =>
      el.textContent.includes(text),
    ),
  )
  expect(item).toBeTruthy()
  item.click()
  await flushPromises()
}
function deferred() {
  let resolve!: () => void
  let reject!: (e: Error) => void
  const promise = new Promise<void>((a, b) => {
    resolve = a
    reject = b
  })
  return { promise, resolve, reject }
}

describe('runner cockpit progressive disclosure and safety', () => {
  it('defaults to Overview with cached offline evidence; selection reveals owner/activity, not upfront identifiers', async () => {
    await setup()
    expect(w.get('[role="tab"][data-state="active"]').text()).toBe('Overview')
    expect(w.text()).toContain('Runner offline · Last confirmed inventory')
    expect(w.text()).not.toContain('inspection failed')
    expect(w.text()).not.toContain('revision-secret')
    expect(w.find('[aria-label="Selected resource"]').exists()).toBe(false)
    await inspect('Base v1')
    const inspector = w.get('[aria-label="Selected resource"]')
    for (const text of [
      'History',
      'Observed: unknown',
      'Lifecycle: ready',
      'Pinned workspace',
      'Alice',
      '2026-10-01',
      'Unknown',
    ])
      expect(inspector.text()).toContain(text)
    expect(inspector.text()).not.toContain('Current default')
    expect(inspector.text()).not.toContain('revision-secret')
    await present(button('Back to runners')).trigger('click')
    expect(w.emitted('back')).toHaveLength(1)
  })
  it('excludes tombstones from stored counts and exposes read-only deleted history', async () => {
    present(data.value).generations.push(
      generation({
        id: 'deleted',
        name: 'Deleted base',
        status: 'deleted',
        is_pending: true,
        assignment_status: 'deleted',
      }),
    )
    await setup()
    expect(w.text()).toContain('2 images')
    await tab('Inventory')
    expect(w.text()).toContain('Base / build images · 2')
    expect(w.text()).not.toContain('Deleted base')
    await present(button('Show deleted history')).trigger('click')
    await inspect('Deleted base')
    const inspector = w.get('[aria-label="Selected resource"]')
    for (const text of [
      'Current default',
      'Pending attempt',
      'Build new generation',
      'Delete this generation',
      'Delete runner assignment',
    ])
      expect(inspector.text()).not.toContain(text)
    expect(inspector.find('[aria-label="Image actions"]').exists()).toBe(false)
  })
  it.each(['deleted', 'retired', 'deactivated'])(
    'does not rebuild or remove a %s assignment',
    async (assignment_status) => {
      present(data.value).generations[1] = generation({ assignment_status })
      await setup()
      await inspect()
      expect(w.get('[aria-label="Selected resource"]').text()).not.toContain('Current default')
      expect(button('Build new generation')).toBeUndefined()
      await menu('Delete this generation')
      expect(w.get('[aria-label="Deletion confirmation"]').text()).toContain('image:current')
      expect(document.body.textContent).not.toContain('Delete runner assignment')
    },
  )
  it.each([
    ['Delete this generation', 'image:current', 'Base v2'],
    ['Delete runner assignment', 'assignment:assignment', 'Recipe'],
  ])(
    'routes %s to the correct dialog target/name and reloads after request',
    async (action, target, name) => {
      await setup()
      await inspect()
      expect(w.find('[aria-label="Deletion confirmation"]').exists()).toBe(false)
      await menu(action)
      expect(w.get('[aria-label="Deletion confirmation"]').text()).toContain(`${target} · ${name}`)
      await present(button('Request deletion')).trigger('click')
      expect(state.load).toHaveBeenCalledTimes(1)
      await present(button('Close deletion')).trigger('click')
      expect(w.find('[aria-label="Deletion confirmation"]').exists()).toBe(false)
    },
  )
  it('gates duplicate rebuilds while pending and shows deferred failure without reloading', async () => {
    const request = deferred()
    state.rebuild.mockReturnValue(request.promise)
    await setup()
    await inspect()
    await present(button('Build new generation')).trigger('click')
    await present(button('Build new generation')).trigger('click')
    expect(state.rebuild).toHaveBeenCalledExactlyOnceWith('definition', 'r', { action: 'rebuild' })
    expect(present(button('Build new generation')).attributes('disabled')).toBeDefined()
    request.reject(new Error('Rebuild refused'))
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toContain('Rebuild refused')
    expect(state.load).not.toHaveBeenCalled()
  })
  it('does not mount admin resource editing or runner actions for a non-admin', async () => {
    state.auth.isAdmin = false
    await setup()
    expect(button('Edit runner resources')).toBeUndefined()
    expect(button('Runner actions')).toBeUndefined()
  })
  it('leaves an instance runner to instance admins', async () => {
    const instanceRunner = { ...runner, organization_id: null }
    await setup(instanceRunner)
    expect(button('Runner actions')).toBeUndefined()
    state.auth.isAdmin = false
    state.auth.isInstanceAdmin = true
    await setup(instanceRunner)
    expect(button('Edit runner resources')).toBeDefined()
    expect(button('Runner actions')).toBeDefined()
  })
})

describe('retained generation selection', () => {
  it('inspects the active generation when a deleted-first tombstone shares its physical reference', async () => {
    present(data.value).generations.unshift(
      generation({
        id: 'deleted',
        name: 'Deleted collision',
        status: 'deleted',
        assignment_status: 'deleted',
      }),
    )
    nth(present(data.value).runtimes, 0).resources = [
      resource({ image_id: null, state: 'present' }),
    ]
    await setup()
    const map = w.findComponent(RunnerDependencyMap)
    const graph = buildRunnerTopology(map.props('runtimes'), present(data.value).generations)
    const physical = present(
      graph.nodes.find((n) => n.resource?.physical_id === '/images/base.qcow2'),
    )
    expect(physical.generation?.id).toBe('current')
    map.vm.$emit('select', physical)
    await flushPromises()
    const inspector = w.get('[aria-label="Selected resource"]')
    expect(inspector.text()).toContain('Base v2')
    expect(inspector.text()).toContain('Current default')
    expect(inspector.text()).not.toContain('Deleted collision')
    await menu('Delete this generation')
    expect(w.get('[aria-label="Deletion confirmation"]').text()).toContain(
      'image:current · Base v2',
    )
  })
})

describe('effective cached inventory freshness', () => {
  beforeEach(() => {
    // Only the clock and its interval are fake: menu/flushPromises scheduling stays real.
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(new Date('2026-10-03T12:00:00Z'))
    present(data.value).runner_online = true
    present(data.value).latest_complete = true
    const timestamp = new Date().toISOString()
    present(data.value).runtimes[0] = {
      ...nth(present(data.value).runtimes, 0),
      fresh: true,
      collected_at: timestamp,
      received_at: timestamp,
    }
  })

  async function onlineSetup() {
    await setup()
    await w.setProps({ runner: { ...runner, status: 'online' } })
  }
  function effectiveRuntime() {
    return nth(w.findComponent(RunnerDependencyMap).props('runtimes'), 0)
  }

  it('expires confirmed freshness as the clock advances without a new snapshot', async () => {
    await onlineSetup()
    expect(effectiveRuntime().fresh).toBe(true)
    expect(w.text()).toContain('Recent inventory · Cached, not live')
    await vi.advanceTimersByTimeAsync(315_000)
    expect(effectiveRuntime().fresh).toBe(false)
    expect(effectiveRuntime().resources).toEqual(nth(present(data.value).runtimes, 0).resources)
    expect(nth(present(data.value).runtimes, 0).fresh).toBe(true)
    expect(w.text()).toContain('Stale inventory')
    expect(w.text()).not.toContain('Recent inventory')
  })

  it.each([
    ['collected_at', null],
    ['received_at', null],
    ['collected_at', 'invalid'],
    ['received_at', 'invalid'],
    ['collected_at', '2026-10-03T11:54:59Z'],
    ['received_at', '2026-10-03T11:54:59Z'],
    ['collected_at', '2026-10-03T12:00:01Z'],
    ['received_at', '2026-10-03T12:00:01Z'],
  ] as const)('requires recent non-future %s (%s)', async (field, timestamp) => {
    nth(present(data.value).runtimes, 0)[field] = timestamp
    await onlineSetup()
    expect(effectiveRuntime().fresh).toBe(false)
    expect(w.text()).toContain('Stale inventory')
    expect(nth(present(data.value).runtimes, 0).fresh).toBe(true)
  })
})
