import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import WorkspacesView from './WorkspacesView.vue'
import WorkspaceCard from '@/components/workspaces/WorkspaceCard.vue'
import { getRunnerMetricsLatest } from '@/services/runners.api'
import type { Workspace } from '@opencuria/client/types/workspaces'
import {
  type Runner,
  type RunnerSystemMetrics,
  type VmSystemMetrics,
} from '@opencuria/client/types/runners'
import { buildRunnerSystemMetrics } from '@opencuria/client/types/runners.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import { present } from '@/components/queries.fixtures'

const workspaceStore = {
  workspaces: [] as Workspace[],
  loading: false,
  loaded: true,
  error: null,
  getWorkspaceTransitionLabel: (): string | null => null,
}
const runnerStore = {
  runners: [{ id: 'runner-1' }, { id: 'runner-2' }] as Runner[],
  fetchRunners: vi.fn(),
}
const push = vi.fn()

vi.mock('@/stores/workspaces', () => ({ useWorkspaceStore: () => workspaceStore }))
vi.mock('@/stores/runners', () => ({ useRunnerStore: () => runnerStore }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/services/runners.api', () => ({ getRunnerMetricsLatest: vi.fn() }))

function makeWorkspace(id: string, overrides: Partial<Workspace> = {}): Workspace {
  return buildWorkspace({
    id,
    name: id,
    qemu_disk_size_gb: 128,
    last_activity_at: '2026-10-16T12:00:00Z',
    created_at: '2026-10-16T12:00:00Z',
    updated_at: '2026-10-16T12:00:00Z',
    ...overrides,
  })
}

const GIB = 1024 ** 3

function metrics(cpuPercent = 85): RunnerSystemMetrics {
  return buildRunnerSystemMetrics({
    timestamp: '2026-10-16T12:00:00Z',
    cpu_usage_percent: 10,
    ram_used_bytes: GIB,
    ram_total_bytes: 8 * GIB,
    disk_used_bytes: 900 * GIB,
    disk_total_bytes: 1024 * GIB,
    vm_metrics: {
      running: {
        cpu_usage_percent: cpuPercent,
        ram_used_bytes: GIB,
        ram_total_bytes: 4 * GIB,
        // Host overlay allocation near capacity must not count as a full disk.
        disk_used_bytes: 127 * GIB,
        disk_total_bytes: 128 * GIB,
      },
    },
  })
}

function diskUsage(usedGib: number, freeGib: number, observedAt = new Date().toISOString()) {
  return {
    used_bytes: usedGib * GIB,
    free_bytes: freeGib * GIB,
    total_bytes: (usedGib + freeGib) * GIB,
    observed_at: observedAt,
  }
}

const latest = vi.mocked(getRunnerMetricsLatest)
const mounted: ReturnType<typeof mount>[] = []
function mountView() {
  const wrapper = mount(WorkspacesView, {
    global: { stubs: { CreateWorkspaceDialog: true, WorkspaceActions: true } },
  })
  mounted.push(wrapper)
  return wrapper
}

describe('WorkspacesView workspace storage', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    workspaceStore.workspaces = [
      makeWorkspace('running', { disk_usage: diskUsage(4, 12) }),
      makeWorkspace('stopped', {
        status: 'stopped',
        disk_usage: diskUsage(19, 1, new Date(Date.now() - 3 * 3600_000).toISOString()),
      }),
      makeWorkspace('unknown', { runner_id: 'runner-2', disk_usage: null }),
    ]
    latest
      .mockReset()
      .mockImplementation((runnerId) =>
        runnerId === 'runner-2'
          ? Promise.reject(new Error('No metrics available'))
          : Promise.resolve(metrics()),
      )
    push.mockReset()
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => {
      wrapper.unmount()
    })
    vi.useRealTimers()
    vi.restoreAllMocks()
    workspaceStore.loading = false
    workspaceStore.loaded = true
  })

  it('tells a search without matches apart from an empty organization', async () => {
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('input').setValue('nope')
    const empty = wrapper.get('[data-testid="workspaces-no-results"]')
    expect(empty.text()).toContain('Nothing matches “nope”')
    await empty.get('button').trigger('click')
    expect(wrapper.findAllComponents(WorkspaceCard)).toHaveLength(3)
  })

  it('F080 prioritizes runner offline on cards while an operation is interrupted', async () => {
    workspaceStore.workspaces = [makeWorkspace('offline', { runner_online: false })]
    vi.spyOn(workspaceStore, 'getWorkspaceTransitionLabel').mockReturnValue('Capturing')
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.getComponent(WorkspaceCard).get('[title="Runner offline"]').text()).toBe(
      'Runner offline',
    )
  })

  it("highlights an almost full disk and dates a stopped workspace's last measurement", async () => {
    const wrapper = mountView()
    await flushPromises()
    const stopped = present(wrapper.findAllComponents(WorkspaceCard)[1]).get(
      '[data-testid="workspace-card-disk"]',
    )
    expect(stopped.get('span').classes()).toContain('text-amber-600')
    expect(stopped.attributes('title')).toBe('19.0 GiB of 20.0 GiB used (95%) · measured 3h ago')
  })

  it('warns about high VM CPU or memory, never about counters the runner could not read', async () => {
    const warns = async (vm: VmSystemMetrics) => {
      latest.mockResolvedValue({ ...metrics(), vm_metrics: { running: vm } })
      const wrapper = mountView()
      await flushPromises()
      const card = present(wrapper.findAllComponents(WorkspaceCard)[0])
      return card.find('[title="High usage"]').exists()
    }
    expect(
      await warns({ cpu_usage_percent: 85, ram_used_bytes: GIB, ram_total_bytes: 4 * GIB }),
    ).toBe(true)
    expect(
      await warns({ cpu_usage_percent: 10, ram_used_bytes: 3.5 * GIB, ram_total_bytes: 4 * GIB }),
    ).toBe(true)
    expect(
      await warns({ cpu_usage_percent: 10, ram_used_bytes: GIB, ram_total_bytes: 4 * GIB }),
    ).toBe(false)
    expect(await warns({ disk_used_bytes: 127 * GIB, disk_total_bytes: 128 * GIB })).toBe(false)
    expect(await warns({ ram_used_bytes: 4 * GIB })).toBe(false)
  })

  it('keeps a blocked operation visible without opening its actions menu', async () => {
    workspaceStore.workspaces = [makeWorkspace('blocked', { intervention_required: true })]
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.getComponent(WorkspaceCard).get('[title="Checking state"]').text()).toBe(
      'Checking state',
    )
  })
})
