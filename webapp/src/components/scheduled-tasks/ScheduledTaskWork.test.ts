import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { defaultScheduleDraft } from '@opencuria/chat-core/scheduleDrafts'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import type { ScheduledTaskForm } from '@/composables/scheduledTasks/useScheduledTaskForm'
import { selectStubs } from '@/components/ui/stubs.fixtures'
import ScheduledTaskWork from './ScheduledTaskWork.vue'

const HarnessChatInputStub = {
  name: 'HarnessChatInput',
  props: ['task', 'selection', 'session', 'skillOptions', 'run'],
  emits: ['update:prompt', 'update:mode', 'update:skill-ids', 'uploading'],
  template: '<div data-testid="chat-input" />',
}

const WORKSPACES = [
  buildWorkspace({ id: 'running', name: 'Alpha' }),
  buildWorkspace({ id: 'stopped', name: 'Beta', status: 'stopped' }),
  buildWorkspace({ id: 'offline', name: 'Gamma', runner_online: false }),
]

function form(overrides: Partial<ScheduledTaskForm> = {}): ScheduledTaskForm {
  return {
    name: 'Review',
    workspace_id: '',
    prompt: 'Check deps',
    mode: 'build',
    harness_id: 'native',
    model: '',
    reasoning_effort: '',
    skill_ids: [],
    schedule: defaultScheduleDraft('UTC'),
    timezone_name: 'UTC',
    enabled: true,
    ...overrides,
  }
}

function mountWork(
  overrides: Partial<ScheduledTaskForm> = {},
  errors: Record<string, string> = {},
  workspaces: Workspace[] = WORKSPACES,
) {
  return mount(ScheduledTaskWork, {
    props: { form: form(overrides), errors, workspaces, skills: [], busy: false, resetKey: 1 },
    global: { stubs: { ...selectStubs, HarnessChatInput: HarnessChatInputStub } },
  })
}

describe('ScheduledTaskWork', () => {
  it('reports name, workspace and instruction edits as form fields', async () => {
    const wrapper = mountWork()
    await wrapper.get('[data-testid="task-name"]').setValue('Nightly')
    wrapper.getComponent(selectStubs.Select).vm.$emit('update:modelValue', 'stopped')
    const input = wrapper.getComponent(HarnessChatInputStub)
    input.vm.$emit('update:prompt', 'New prompt')
    input.vm.$emit('update:skill-ids', ['skill-1'])
    input.vm.$emit('uploading', true)
    expect(wrapper.emitted('update')).toEqual([
      ['name', 'Nightly'],
      ['workspace_id', 'stopped'],
      ['prompt', 'New prompt'],
      ['skill_ids', ['skill-1']],
    ])
    expect(wrapper.emitted('uploading')).toEqual([[true]])
    expect(wrapper.findAll('.option').map((option) => option.text())).toEqual([
      'Alpharunning',
      'Betastopped',
      'Gammarunning',
    ])
  })

  it('takes no text while the task is being saved', async () => {
    const wrapper = mountWork()
    expect(wrapper.getComponent(HarnessChatInputStub).props('run')).toMatchObject({ locked: false })
    await wrapper.setProps({ busy: true })
    expect(wrapper.getComponent(HarnessChatInputStub).props('run')).toMatchObject({ locked: true })
  })

  it('allows file mentions only for a running workspace with an online runner', () => {
    const running = mountWork({ workspace_id: 'running' })
    expect(running.getComponent(HarnessChatInputStub).props('task').filesAvailable).toBe(true)
    expect(running.find('[data-testid="files-disabled-hint"]').exists()).toBe(false)
    const offline = mountWork({ workspace_id: 'offline' })
    expect(offline.getComponent(HarnessChatInputStub).props('task').filesAvailable).toBe(false)
    expect(offline.find('[data-testid="files-disabled-hint"]').exists()).toBe(true)
    expect(mountWork().find('[data-testid="files-disabled-hint"]').exists()).toBe(false)
  })

  it('notes that a stopped workspace resumes and shows field errors', () => {
    expect(mountWork({ workspace_id: 'stopped' }).text()).toContain(
      'Stopped workspace resumes automatically at run time.',
    )
    const invalid = mountWork(
      { workspace_id: 'stopped' },
      { name: 'Name required', workspace_id: 'Pick a workspace', prompt: 'Say what to do' },
    )
    expect(invalid.text()).toContain('Name required')
    expect(invalid.text()).toContain('Pick a workspace')
    expect(invalid.text()).not.toContain('resumes automatically')
    expect(invalid.getComponent(HarnessChatInputStub).props('task').promptError).toBe(
      'Say what to do',
    )
  })
})
