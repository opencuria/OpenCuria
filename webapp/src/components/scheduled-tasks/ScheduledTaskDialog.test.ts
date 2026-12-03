import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, provide, inject } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import ScheduledTaskDialog from './ScheduledTaskDialog.vue'
import { useAuthStore } from '@/stores/auth'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import type { ScheduledTaskPrefill } from '@/stores/scheduledTasks'
import type { ScheduledTask, ScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks'
import { nextDateAt } from '@opencuria/chat-core/scheduledTasks'
import {
  buildScheduledTask,
  buildScheduledTaskRun,
} from '@opencuria/chat-core/scheduledTasks.fixtures'

const providerMocks = vi.hoisted(() => ({ load: vi.fn() }))
const api = vi.hoisted(() => ({
  listScheduledTasks: vi.fn(),
  createScheduledTask: vi.fn(),
  updateScheduledTask: vi.fn(),
  deleteScheduledTask: vi.fn(),
  runScheduledTaskNow: vi.fn(),
  listScheduledTaskRuns: vi.fn(),
}))
const workspaceMocks = vi.hoisted(() => ({
  workspaces: [] as Record<string, unknown>[],
  fetchWorkspaces: vi.fn(),
}))
const skillMocks = vi.hoisted(() => ({
  skills: [] as Record<string, unknown>[],
  fetchSkills: vi.fn(),
}))
const notificationMocks = vi.hoisted(() => ({ success: vi.fn(), info: vi.fn(), error: vi.fn() }))
vi.mock('@/services/scheduledTasks.api', () => api)
vi.mock('@/stores/workspaces', () => ({ useWorkspaceStore: () => workspaceMocks }))
vi.mock('@/stores/skills', () => ({ useSkillStore: () => skillMocks }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => notificationMocks }))
vi.mock('@/services/providerCatalog', () => ({ loadProviderModelsCached: providerMocks.load }))
vi.mock('@/services/recentModels', () => ({
  useRecentModels: () => ({ entries: { value: [] } }),
  recentCatalogModels: () => [],
}))
vi.mock('@/services/socket', () => ({
  listWorkspaceFiles: vi.fn(() => Promise.resolve({ entries: [] })),
  findWorkspaceFiles: vi.fn(),
  onEvent: vi.fn(() => () => undefined),
  subscribeToWorkspace: vi.fn(() => () => undefined),
}))

const task: ScheduledTask = buildScheduledTask({
  name: 'Weekly review',
  workspace_id: 'ws-1',
  prompt: 'Review open issues',
  mode: 'plan',
  recurrence: 'weekly',
  weekdays: [0, 1, 2, 3, 4],
  local_time: '09:30',
  timezone_name: 'Europe/Berlin',
  next_run_at: '2026-10-08T07:30:00Z',
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
})
const run: ScheduledTaskRun = buildScheduledTaskRun({
  scheduled_for: '2026-10-08T07:30:00Z',
  status: 'running',
  session_id: 'session-1',
  started_at: '2026-10-08T07:31:00Z',
})
const editorStub = defineComponent({
  props: {
    modelValue: { type: String, default: '' },
    ariaInvalid: Boolean,
    ariaLabel: String,
    ariaDescribedby: String,
  },
  emits: ['update:modelValue'],
  setup(props, { emit, attrs }) {
    return () =>
      h('textarea', {
        ...attrs,
        'data-testid': 'task-prompt',
        value: props.modelValue,
        onInput: (event: Event) => {
          emit('update:modelValue', (event.target as HTMLTextAreaElement).value)
        },
      })
  },
})
const passthrough = defineComponent({
  setup(_, { slots }) {
    return () => h('div', slots['default']?.())
  },
})
const selectUpdateKey = Symbol('select-update')
const tabsModelKey = Symbol('tabs-model')

async function mountDialog(
  mode: 'edit' | 'new' = 'edit',
  selectedTask = task,
  prefill: ScheduledTaskPrefill | null = null,
) {
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.activeOrganizationId = 'org-1'
  workspaceMocks.workspaces = [
    {
      id: 'ws-1',
      name: 'Project Alpha',
      status: 'stopped',
      runner_online: true,
      active_operation: null,
    },
  ]
  skillMocks.skills = [{ id: 'skill-1', name: 'Review skill' }]
  const store = useScheduledTaskStore()
  store.tasks = [selectedTask]
  if (mode === 'new') store.openNew(prefill)
  else store.openTask(selectedTask.id)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/workspaces/:id', component: { template: '<div />' } },
    ],
  })
  await router.push('/')
  await router.isReady()
  const wrapper = mount(ScheduledTaskDialog, {
    props: { open: true },
    global: {
      plugins: [router],
      stubs: {
        ComposerRichEditor: editorStub,
        ModelPicker: true,
        HarnessChatInput: defineComponent({
          name: 'HarnessChatInput',
          props: {
            prompt: { type: String, default: '' },
            harnessId: { type: String, default: 'native' },
            mode: { type: String, default: 'build' },
            model: { type: String, default: '' },
            effort: { type: String, default: '' },
            promptError: { type: String, default: '' },
            skillIds: { type: Array, default: () => [] },
            disabled: Boolean,
          },
          emits: [
            'update:prompt',
            'update:skillIds',
            'update:model',
            'update:effort',
            'update:mode',
            'update:harnessId',
          ],
          setup(props, { emit }) {
            return () =>
              h('div', [
                h('textarea', {
                  'data-testid': 'task-prompt',
                  value: props.prompt,
                  disabled: props.disabled,
                  onInput: (event: Event) => {
                    emit('update:prompt', (event.target as HTMLTextAreaElement).value)
                  },
                }),
                props.promptError
                  ? h('p', { 'data-testid': 'task-prompt-error' }, props.promptError)
                  : null,
              ])
          },
        }),
        DropdownMenu: passthrough,
        DropdownMenuTrigger: passthrough,
        DropdownMenuContent: passthrough,
        DropdownMenuItem: defineComponent({
          emits: ['select'],
          setup(_, { slots, attrs, emit }) {
            return () =>
              h(
                'button',
                {
                  type: 'button',
                  ...attrs,
                  onClick: (event: MouseEvent) => {
                    event.preventDefault()
                    emit('select', event)
                  },
                },
                slots['default']?.(),
              )
          },
        }),
        Dialog: defineComponent({
          props: { open: Boolean },
          emits: ['update:open'],
          setup(props, { slots, emit }) {
            return () =>
              props.open
                ? h('div', [
                    h('button', {
                      type: 'button',
                      'data-testid': 'simulate-dialog-outside-click',
                      onClick: () => {
                        emit('update:open', false)
                      },
                    }),
                    slots['default']?.(),
                  ])
                : null
          },
        }),
        DialogContent: passthrough,
        DialogDescription: passthrough,
        DialogFooter: passthrough,
        DialogHeader: passthrough,
        DialogTitle: passthrough,
        Tabs: defineComponent({
          props: { modelValue: String },
          emits: ['update:modelValue'],
          setup(props, { slots, emit }) {
            provide(tabsModelKey, { props, emit })
            return () => h('div', slots['default']?.())
          },
        }),
        TabsContent: defineComponent({
          props: { value: String },
          setup(props, { slots, attrs }) {
            const tabs = inject<{
              props: { modelValue?: string }
              emit: (event: string, value: string) => void
            }>(tabsModelKey)
            return () =>
              props.value === tabs?.props.modelValue
                ? h('div', { ...attrs, 'data-tab-content': props.value }, slots['default']?.())
                : null
          },
        }),
        TabsList: passthrough,
        TabsTrigger: defineComponent({
          props: { value: String },
          setup(props, { slots, attrs }) {
            const tabs = inject<{
              props: { modelValue?: string }
              emit: (event: string, value: string) => void
            }>(tabsModelKey)
            return () =>
              h(
                'button',
                {
                  type: 'button',
                  ...attrs,
                  onClick: () => {
                    if (props.value) tabs?.emit('update:modelValue', props.value)
                  },
                },
                slots['default']?.(),
              )
          },
        }),
        Select: defineComponent({
          props: { modelValue: String, disabled: Boolean },
          emits: ['update:modelValue'],
          setup(props, { slots, emit }) {
            provide(selectUpdateKey, (value: string) => {
              emit('update:modelValue', value)
            })
            return () =>
              h(
                'div',
                { 'aria-disabled': props.disabled ? 'true' : undefined },
                slots['default']?.(),
              )
          },
        }),
        SelectTrigger: defineComponent({
          setup(_, { slots, attrs }) {
            return () => h('button', { type: 'button', ...attrs }, slots['default']?.())
          },
        }),
        SelectValue: defineComponent({ setup: () => () => h('span', 'Select a workspace…') }),
        SelectContent: passthrough,
        SelectItem: defineComponent({
          props: { value: String },
          setup(props, { slots, attrs }) {
            const update = inject<(value: string) => void>(selectUpdateKey)
            return () =>
              h(
                'button',
                { type: 'button', ...attrs, onClick: () => props.value && update?.(props.value) },
                slots['default']?.(),
              )
          },
        }),
      },
    },
  })
  await flushPromises()
  return { wrapper, router, store }
}

beforeEach(() => {
  vi.clearAllMocks()
  providerMocks.load.mockResolvedValue([])
  api.listScheduledTasks.mockResolvedValue([task])
  api.listScheduledTaskRuns.mockResolvedValue([run])
  api.createScheduledTask.mockImplementation((values: Partial<ScheduledTask>) =>
    Promise.resolve({
      ...task,
      ...values,
      id: 'task-new',
    }),
  )
  api.updateScheduledTask.mockImplementation((_id: string, values: Partial<ScheduledTask>) =>
    Promise.resolve({ ...task, ...values }),
  )
  api.runScheduledTaskNow.mockResolvedValue(run)
  api.deleteScheduledTask.mockResolvedValue(undefined)
})

describe('ScheduledTaskDialog', () => {
  afterEach(() => {
    document.body
      .querySelectorAll('[data-testid="composer-suggestions-portal"]')
      .forEach((node) => {
        node.remove()
      })
  })

  it('validates the prompt without separate skill or file panels', async () => {
    const { wrapper } = await mountDialog('new')
    await wrapper.get('[data-testid="task-prompt"]').setValue('draft')
    await wrapper.get('[data-testid="task-prompt"]').setValue('')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    expect(wrapper.get('[data-testid="save-task"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="skills-picker"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="toggle-files"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="workspace-files"]').exists()).toBe(false)
  })

  it('defaults to a one-time run at the next 09:00 and saves its date', async () => {
    const { wrapper } = await mountDialog('new')
    expect(wrapper.get('[data-testid="schedule-mode-once"]').attributes('aria-checked')).toBe(
      'true',
    )
    expect(wrapper.find('[data-testid="weekday-picker"]').exists()).toBe(false)
    const zone = (wrapper.get('[data-testid="task-timezone"]').element as HTMLInputElement).value
    const date = nextDateAt('09:00', zone)
    expect((wrapper.get('[data-testid="task-date"]').element as HTMLInputElement).value).toBe(date)
    expect(wrapper.get('[data-testid="schedule-summary"]').text()).toMatch(/Once · .* · 09:00/)
    expect(wrapper.get('[data-testid="schedule-summary"]').text()).toContain(`in ${zone}`)
    await wrapper.get('[data-testid="task-time"]').setValue('10:15')
    await wrapper.get('[data-testid="task-name"]').setValue('Release check')
    await wrapper.get('[data-testid="task-prompt"]').setValue('Check the release')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await flushPromises()
    expect(api.createScheduledTask).toHaveBeenCalledWith(
      expect.objectContaining({
        recurrence: 'once',
        run_date: date,
        local_time: '10:15',
        weekdays: [],
        cron_expression: '',
      }),
    )
  })

  it('blocks an enabled one-time run in the past', async () => {
    const { wrapper } = await mountDialog('new')
    await wrapper.get('[data-testid="task-name"]').setValue('Too late')
    await wrapper.get('[data-testid="task-prompt"]').setValue('Review issues')
    await wrapper.get('[data-testid="task-date"]').setValue('2020-01-01')
    expect(wrapper.get('[data-testid="task-date-error"]').text()).toBe(
      'Choose a future date and time.',
    )
    expect(wrapper.get('[data-testid="schedule-summary"]').text()).toContain('Next run · None')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await flushPromises()
    expect(api.createScheduledTask).not.toHaveBeenCalled()
  })

  it('restores Claude task mode and selected skills when editing', async () => {
    const claudeTask: ScheduledTask = {
      ...task,
      harness_id: 'claude',
      model: 'opus',
      reasoning_effort: 'low',
      skill_ids: ['skill-1'],
    }
    const { wrapper } = await mountDialog('edit', claudeTask)
    const composer = wrapper.findComponent({ name: 'HarnessChatInput' })
    expect(composer.props()).toMatchObject({
      harnessId: 'claude',
      mode: 'plan',
      model: 'opus',
      effort: 'low',
      skillIds: ['skill-1'],
    })

    await wrapper.get('[data-testid="task-name"]').setValue('Claude review')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await flushPromises()
    expect(api.updateScheduledTask).toHaveBeenCalledWith(
      claudeTask.id,
      expect.objectContaining({
        harness_id: 'claude',
        model: 'opus',
        reasoning_effort: 'low',
        skill_ids: ['skill-1'],
      }),
    )
  })

  it('opens custom cron tasks in the cron editor and blocks invalid expressions', async () => {
    const { wrapper } = await mountDialog('edit', {
      ...task,
      recurrence: 'cron',
      weekdays: [],
      cron_expression: '0 9 1 * *',
    })
    expect(wrapper.get('[data-testid="schedule-mode-cron"]').attributes('aria-checked')).toBe(
      'true',
    )
    expect(wrapper.get('[data-testid="schedule-summary"]').text()).toContain(
      'Day 1 of month · 09:00',
    )
    await wrapper.get('[data-testid="task-cron"]').setValue('61 * * * *')
    expect(wrapper.get('[data-testid="task-cron-error"]').text()).toContain('between 0 and 59')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await flushPromises()
    expect(api.updateScheduledTask).not.toHaveBeenCalled()
  })

  it('saves a weekly task through shared store, but does not run it', async () => {
    const { wrapper, store } = await mountDialog('new')
    await wrapper.get('[data-testid="schedule-mode-times"]').trigger('click')
    await wrapper.get('[data-testid="task-name"]').setValue('Morning check')
    await wrapper.get('[data-testid="task-prompt"]').setValue('Check build health')
    await wrapper.get('[data-testid="task-timezone"]').setValue('Europe/Berlin')
    await wrapper.get('[data-testid="weekdays-weekdays"]').trigger('click')
    await wrapper.get('[data-testid="weekday-0"]').trigger('click')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await flushPromises()
    expect(api.createScheduledTask).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Morning check',
        workspace_id: 'ws-1',
        prompt: 'Check build health',
        skill_ids: [],
        mode: 'build',
        harness_id: 'native',
        model: '',
        reasoning_effort: '',
        recurrence: 'weekly',
        weekdays: [1, 2, 3, 4],
        timezone_name: 'Europe/Berlin',
      }),
    )
    expect(store.tasks.some((item) => item.id === 'task-new')).toBe(true)
    expect(api.runScheduledTaskNow).not.toHaveBeenCalled()
    expect(wrapper.emitted('update:open')).toBeUndefined()
    expect(wrapper.find('[data-testid="composer-send"]').exists()).toBe(false)
  })

  it('shows why the server rejected a save and clears it on the next edit', async () => {
    api.createScheduledTask.mockRejectedValueOnce(new Error('No model selected.'))
    const { wrapper } = await mountDialog('new')
    await wrapper.get('[data-testid="task-name"]').setValue('Morning check')
    await wrapper.get('[data-testid="task-prompt"]').setValue('Check build health')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="task-save-error"]').text()).toBe('No model selected.')
    expect(wrapper.emitted('update:open')).toBeUndefined()
    await wrapper.get('[data-testid="task-name"]').setValue('Morning check 2')
    expect(wrapper.find('[data-testid="task-save-error"]').exists()).toBe(false)
  })

  it('reports a failed run now and a paused save', async () => {
    api.runScheduledTaskNow.mockRejectedValueOnce(new Error('Workspace is gone'))
    const { wrapper } = await mountDialog()
    await wrapper.get('[data-testid="run-now"]').trigger('click')
    await flushPromises()
    expect(notificationMocks.error).toHaveBeenCalledWith('Task could not run', 'Workspace is gone')

    await wrapper.get('[data-testid="task-name"]').setValue('Paused check')
    await wrapper.findComponent({ name: 'ScheduledTaskSchedule' }).vm.$emit('update:enabled', false)
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await flushPromises()
    expect(notificationMocks.success).toHaveBeenCalledWith(
      'Schedule saved',
      'Paused check is paused.',
    )
  })

  it('previews a paused task from its schedule, not its stale next run', async () => {
    const { wrapper } = await mountDialog('edit', {
      ...task,
      enabled: false,
      // A Saturday the weekday cadence never hits: left over from before the pause.
      next_run_at: '2099-01-03T08:30:00Z',
    })
    const summary = wrapper.get('[data-testid="schedule-summary"]').text()
    expect(summary).toContain('Next run ·')
    expect(summary).not.toContain('Sat')
  })

  it('guards the close button and Escape with the discard confirmation', async () => {
    const { wrapper } = await mountDialog()
    await wrapper.get('[data-testid="task-name"]').setValue('Unsaved title')

    await wrapper.get('[data-testid="close-task-dialog"]').trigger('click')
    expect(wrapper.text()).toContain('Discard unsaved changes?')
    await wrapper.get('[data-testid="keep-editing"]').trigger('click')
    await wrapper.get('[data-testid="task-settings-tab"]').trigger('keydown.esc')
    expect(wrapper.text()).toContain('Discard unsaved changes?')
    await wrapper.get('[data-testid="keep-editing"]').trigger('click')
    await wrapper.get('[data-testid="simulate-dialog-outside-click"]').trigger('click')
    expect(wrapper.text()).toContain('Discard unsaved changes?')
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })

  it('blocks editing and close while a save is pending', async () => {
    let resolveCreate!: (saved: ScheduledTask) => void
    api.createScheduledTask.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveCreate = resolve
      }),
    )
    const { wrapper } = await mountDialog('new')
    await wrapper.get('[data-testid="task-name"]').setValue('New task')
    await wrapper.get('[data-testid="task-prompt"]').setValue('A valid scheduled task prompt')
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    await nextTick()
    expect(api.createScheduledTask).toHaveBeenCalledTimes(1)
    const settings = wrapper.find('[aria-busy="true"]')
    expect(settings.exists()).toBe(true)
    expect(settings.attributes('inert')).toBeDefined()
    expect(wrapper.find('[aria-disabled="true"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="task-prompt"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="cancel-task"]').trigger('click')
    await wrapper.get('[data-testid="close-task-dialog"]').trigger('click')
    expect(wrapper.emitted('update:open')).toBeUndefined()
    expect(wrapper.text()).not.toContain('Discard unsaved changes?')

    resolveCreate({ ...task, name: 'New task' })
    await flushPromises()
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })

  it('shows run-history errors, retries, and opens the run chat after discarding edits', async () => {
    api.listScheduledTaskRuns.mockRejectedValueOnce(new Error('Run history unavailable'))
    const { wrapper, router } = await mountDialog()
    await wrapper.get('[data-testid="task-runs-tab"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="task-runs-error"]').text()).toContain(
      'Run history unavailable',
    )

    await wrapper.get('[data-testid="task-runs-error"] button').trigger('click')
    await flushPromises()
    expect(api.listScheduledTaskRuns).toHaveBeenCalledTimes(2)
    await wrapper.get('[data-testid="task-settings-tab"]').trigger('click')
    await wrapper.get('[data-testid="task-name"]').setValue('Unsaved title')
    await wrapper.get('[data-testid="task-runs-tab"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="open-run-run-1"]').trigger('click')
    expect(wrapper.text()).toContain('Discard unsaved changes?')
    await wrapper.get('[data-testid="discard-changes"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/workspaces/ws-1?session=session-1')
  })

  it('refuses to save when the selected task is unavailable', async () => {
    const { wrapper, store } = await mountDialog()
    store.tasks = []
    store.openTask('missing')
    await flushPromises()
    expect(wrapper.get('[data-testid="task-unavailable"]').text()).toContain(
      'This task is no longer available.',
    )
    await wrapper.get('[data-testid="save-task"]').trigger('click')
    expect(api.updateScheduledTask).not.toHaveBeenCalled()
    expect(api.createScheduledTask).not.toHaveBeenCalled()
  })

  it('closes an unavailable task without asking to discard changes', async () => {
    const { wrapper, store } = await mountDialog()
    store.tasks = []
    store.openTask('missing')
    await flushPromises()
    expect(wrapper.find('[data-testid="task-unavailable"]').exists()).toBe(true)

    await wrapper.get('[data-testid="close-task-dialog"]').trigger('click')
    expect(wrapper.text()).not.toContain('Discard unsaved changes?')
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })
})
