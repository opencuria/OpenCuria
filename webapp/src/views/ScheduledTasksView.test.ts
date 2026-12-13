import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { defineComponent } from 'vue'
import { toast } from 'vue-sonner'
import ScheduledTasksView from './ScheduledTasksView.vue'
import ScheduleToolbar from '@/components/scheduled-tasks/ScheduleToolbar.vue'
import ScheduleWeekGrid from '@/components/scheduled-tasks/ScheduleWeekGrid.vue'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import type { CalendarBlock } from '@/lib/scheduleCalendar'
import { useAuthStore } from '@/stores/auth'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import { useWorkspaceStore } from '@/stores/workspaces'
import type { ScheduledTask } from '@opencuria/chat-core/scheduledTasks'
import type { Workspace } from '@opencuria/client/types/workspaces'
import {
  buildScheduledTask,
  buildScheduledTaskRun,
} from '@opencuria/chat-core/scheduledTasks.fixtures'
import { present } from '@/components/queries.fixtures'

const api = vi.hoisted(() => ({
  list: vi.fn(),
  update: vi.fn(),
  runs: vi.fn(),
  runNow: vi.fn(),
}))
vi.mock('@/services/scheduledTasks.api', () => ({
  listScheduledTasks: api.list,
  createScheduledTask: vi.fn(),
  updateScheduledTask: api.update,
  deleteScheduledTask: vi.fn(),
  listScheduledTaskRuns: api.runs,
  runScheduledTaskNow: api.runNow,
}))
vi.mock('@/composables/usePolling', () => ({
  usePolling: (fetch: () => Promise<void>) => ({ start: () => void fetch(), stop: vi.fn() }),
}))
vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

const LOCAL_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone

const task = (id: string, overrides: Partial<ScheduledTask> = {}): ScheduledTask =>
  buildScheduledTask({
    id,
    name: `Task ${id}`,
    workspace_id: 'ws-1',
    prompt: 'Check',
    recurrence: 'weekly',
    weekdays: [2],
    timezone_name: LOCAL_ZONE,
    next_run_at: '2026-06-17T09:00:00Z',
    created_at: '',
    updated_at: '',
    ...overrides,
  })

const workspace = (id: string, name: string) => ({ id, name, status: 'running' }) as Workspace

async function mountView(url = '/scheduled-tasks') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/scheduled-tasks', component: ScheduledTasksView },
      { path: '/workspaces/:id', component: defineComponent({ template: '<div />' }) },
    ],
  })
  await router.push(url)
  await router.isReady()
  const wrapper = mount(ScheduledTasksView, {
    global: { plugins: [router] },
    attachTo: document.body,
  })
  await flushPromises()
  return { wrapper, router }
}

function grid(wrapper: Awaited<ReturnType<typeof mountView>>['wrapper']) {
  return wrapper.findComponent(ScheduleWeekGrid)
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 5, 16, 12)) // Tue Jun 16 2026, noon
  vi.clearAllMocks()
  setActivePinia(createPinia())
  useAuthStore().activeOrganizationId = 'org-1'
  useWorkspaceStore().workspaces = [workspace('ws-1', 'Alpha'), workspace('ws-2', 'Beta')]
  api.list.mockResolvedValue([task('a'), task('b', { workspace_id: 'ws-2', enabled: false })])
  api.runs.mockResolvedValue([])
  api.update.mockImplementation((id: string, patch: Partial<ScheduledTask>) =>
    Promise.resolve({
      ...task(id),
      ...patch,
    }),
  )
})

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('ScheduledTasksView', () => {
  it('lists tasks by workspace and draws their runs in the week', async () => {
    await useScheduledTaskStore().refresh()
    const { wrapper } = await mountView()
    const rail = wrapper.get('[data-testid="schedule-task-rail"]')
    expect(rail.text()).toContain('Alpha')
    expect(rail.text()).toContain('Paused')
    expect(api.runs).toHaveBeenCalledWith('a')
    const blocks = grid(wrapper).props('blocks') as CalendarBlock[][]
    expect(
      present(blocks[2])
        .map((block) => block.taskId)
        .sort(),
    ).toEqual(['a', 'b'])
  })

  it('limits the rail to planned and recorded occurrences in the displayed week', async () => {
    api.list.mockResolvedValue([
      task('past', { recurrence: 'once', run_date: '2026-06-10', enabled: false }),
      task('once', { recurrence: 'once', run_date: '2026-06-16', enabled: false }),
      task('future', { recurrence: 'once', run_date: '2026-06-24' }),
      task('monthly', { recurrence: 'cron', cron_expression: '0 9 24 * *' }),
      task('recorded', { recurrence: 'once', run_date: '2026-07-01' }),
    ])
    api.runs.mockImplementation((id: string) =>
      Promise.resolve(
        id === 'recorded'
          ? [
              buildScheduledTaskRun({
                scheduled_for: '2026-06-16T09:00:00Z',
                session_id: 'session-1',
              }),
            ]
          : [],
      ),
    )
    await useScheduledTaskStore().refresh()
    const { wrapper } = await mountView()
    const railIds = () =>
      wrapper
        .findAll('[data-testid^="schedule-rail-task-"]')
        .map((row) => row.attributes('data-testid'))
    expect(railIds()).toEqual(['schedule-rail-task-once', 'schedule-rail-task-recorded'])
    await wrapper.get('[data-testid="schedule-next"]').trigger('click')
    expect(railIds()).toEqual(['schedule-rail-task-future', 'schedule-rail-task-monthly'])
    await wrapper.get('[data-testid="schedule-prev"]').trigger('click')
    await wrapper.get('[data-testid="schedule-prev"]').trigger('click')
    expect(railIds()).toEqual(['schedule-rail-task-past'])
    wrapper.unmount()
  })

  it('shows times in the stored time zone and stores a new choice', async () => {
    writeStored(STORED.scheduleTimeZone, 'Asia/Tokyo')
    const { wrapper } = await mountView()
    expect(grid(wrapper).props('zone')).toBe('Asia/Tokyo')
    wrapper.findComponent(ScheduleToolbar).vm.$emit('update:zoneChoice', 'Europe/Berlin')
    await flushPromises()
    expect(grid(wrapper).props('zone')).toBe('Europe/Berlin')
    expect(readStored(STORED.scheduleTimeZone)).toBe('Europe/Berlin')
    wrapper.unmount()
  })

  it('shows times in the browser zone for an unknown stored zone', async () => {
    writeStored(STORED.scheduleTimeZone, 'Mars/Olympus_Mons')
    const { wrapper } = await mountView()
    expect(grid(wrapper).props('zone')).toBe(LOCAL_ZONE)
    wrapper.unmount()
  })

  it('moves a run and offers undo', async () => {
    await useScheduledTaskStore().refresh()
    const { wrapper } = await mountView()
    const block = present(
      present((grid(wrapper).props('blocks') as CalendarBlock[][])[2]).find(
        (item) => item.taskId === 'a',
      ),
    )
    grid(wrapper).vm.$emit('move', block, new Date(Date.UTC(2026, 5, 17)), 11 * 60 + 15)
    await flushPromises()
    expect(api.update).toHaveBeenCalledWith('a', {
      recurrence: 'weekly',
      weekdays: [2],
      local_time: '11:15',
      cron_expression: '',
      run_date: null,
    })
    const options = present(vi.mocked(toast.success).mock.calls[0])[1] as {
      action: { label: string; onClick: () => void }
    }
    expect(options.action.label).toBe('Undo')
    options.action.onClick()
    await flushPromises()
    expect(api.update).toHaveBeenLastCalledWith('a', {
      recurrence: 'weekly',
      weekdays: [2],
      local_time: '09:00',
      cron_expression: '',
      run_date: null,
    })
  })

  it('reports a failed move and restores the schedule', async () => {
    await useScheduledTaskStore().refresh()
    api.update.mockRejectedValueOnce(new Error('Server unavailable'))
    const { wrapper } = await mountView()
    const block = present(
      present((grid(wrapper).props('blocks') as CalendarBlock[][])[2]).find(
        (item) => item.taskId === 'a',
      ),
    )
    grid(wrapper).vm.$emit('move', block, new Date(Date.UTC(2026, 5, 17)), 11 * 60 + 15)
    await flushPromises()
    expect(toast.error).toHaveBeenCalledWith(
      'Could not change schedule',
      expect.objectContaining({ description: 'Server unavailable' }),
    )
    expect(useScheduledTaskStore().tasks.find((item) => item.id === 'a')?.local_time).toBe('09:00')
    const moved = present((grid(wrapper).props('blocks') as CalendarBlock[][])[2]).find(
      (item) => item.taskId === 'a',
    )
    expect(moved?.start).toBe(9 * 60)
  })
})
