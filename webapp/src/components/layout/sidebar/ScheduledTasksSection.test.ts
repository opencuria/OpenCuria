import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive, ref } from 'vue'
import type { ScheduledTask } from '@opencuria/chat-core/scheduledTasks'
import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'

import ScheduledTasksSection from './ScheduledTasksSection.vue'

const mocks = vi.hoisted(() => ({
  tasks: {
    loaded: true,
    loadError: '',
    openNew: vi.fn(),
    openTask: vi.fn(),
    refresh: vi.fn(() => Promise.resolve()),
  },
  setOpenMobile: vi.fn(),
}))
const tasksStore = reactive(mocks.tasks)
const isMobile = ref(false)

vi.mock('@/stores/scheduledTasks', () => ({ useScheduledTaskStore: () => tasksStore }))
vi.mock('@/components/ui/sidebar', () => ({
  useSidebar: () => ({ isMobile, setOpenMobile: mocks.setOpenMobile }),
}))

function mountSection(tasks: ScheduledTask[]) {
  return mount(ScheduledTasksSection, { props: { tasks } })
}

const ENDED = buildScheduledTask({
  id: 'ended',
  name: 'Once last year',
  recurrence: 'once',
  run_date: '2025-01-01',
  enabled: false,
})

beforeEach(() => {
  vi.clearAllMocks()
  tasksStore.loaded = true
  tasksStore.loadError = ''
  isMobile.value = false
})

describe('ScheduledTasksSection', () => {
  it('lists upcoming and running tasks with cadence and state', () => {
    const wrapper = mountSection([
      buildScheduledTask({ id: 'daily', name: 'Daily triage' }),
      buildScheduledTask({ id: 'running', name: 'Nightly', is_running: true, enabled: false }),
      buildScheduledTask({ id: 'paused', name: 'Paused job', enabled: false, recurrence: 'daily' }),
      ENDED,
    ])
    expect(wrapper.find('[data-testid="scheduled-task-ended"]').exists()).toBe(false)
    const running = wrapper.get('[data-testid="scheduled-task-running"]')
    expect(running.text()).toContain('Running ·')
    expect(running.find('.animate-spin').exists()).toBe(true)
    expect(running.attributes('aria-label')).toMatch(/· Running$/)
    expect(
      wrapper.get('[data-testid="scheduled-task-paused"]').find('[aria-label="Paused"]').exists(),
    ).toBe(true)
    expect(wrapper.get('[data-testid="scheduled-task-daily"]').attributes('aria-label')).toMatch(
      /^Open scheduled task Daily triage · /,
    )
  })

  it('opens tasks, new tasks and the calendar', async () => {
    const wrapper = mountSection([buildScheduledTask({ id: 't1' })])
    await wrapper.get('[data-testid="scheduled-task-t1"]').trigger('click')
    await wrapper.get('[data-testid="new-scheduled-task"]').trigger('click')
    await wrapper.get('[data-testid="open-schedule-calendar"]').trigger('click')
    await flushPromises()
    expect(tasksStore.openTask).toHaveBeenCalledWith('t1')
    expect(tasksStore.openNew).toHaveBeenCalledOnce()
    expect(wrapper.emitted('open-all')).toHaveLength(1)
    expect(mocks.setOpenMobile).not.toHaveBeenCalled()
  })

  it('closes the mobile drawer before opening a task', async () => {
    isMobile.value = true
    const frames = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
      callback(0)
      return 0
    })
    const wrapper = mountSection([buildScheduledTask({ id: 't1' })])
    await wrapper.get('[data-testid="scheduled-task-t1"]').trigger('click')
    await flushPromises()
    expect(mocks.setOpenMobile).toHaveBeenCalledWith(false)
    expect(tasksStore.openTask).toHaveBeenCalledWith('t1')
    expect(frames).toHaveBeenCalledTimes(2)
    frames.mockRestore()
  })

  it('shows loading, empty and ended-only states', async () => {
    tasksStore.loaded = false
    expect(mountSection([]).find('[data-testid="scheduled-tasks-loading"]').exists()).toBe(true)
    tasksStore.loaded = true
    const empty = mountSection([])
    await empty.get('[data-testid="scheduled-tasks-empty"]').trigger('click')
    expect(tasksStore.openNew).toHaveBeenCalledOnce()
    expect(
      mountSection([ENDED]).find('[data-testid="scheduled-tasks-none-upcoming"]').exists(),
    ).toBe(true)
  })

  it('offers a retry when loading failed', async () => {
    tasksStore.loadError = 'Network down'
    const wrapper = mountSection([])
    expect(wrapper.text()).toContain('Couldn’t load tasks')
    expect(wrapper.find('[data-testid="scheduled-tasks-empty"]').exists()).toBe(false)
    await wrapper.get('[data-testid="retry-scheduled-tasks"]').trigger('click')
    expect(tasksStore.refresh).toHaveBeenCalledWith(true)
  })
})
