import { mount, flushPromises } from '@vue/test-utils'
import { expect, it } from 'vitest'
import RunnerActivityList from './RunnerActivityList.vue'
import type {
  DeletionRequest,
  RunnerActivity,
  RunnerStorage,
} from '@opencuria/client/types/runners'
import {
  buildDeletionGraph,
  buildDeletionRequest,
  buildRunnerStorage,
  buildStorageOperation,
} from '@opencuria/client/types/runners.fixtures'
import { present } from '@/components/queries.fixtures'

const activity = (patch: Partial<RunnerActivity> = {}): RunnerActivity => ({
  id: 'blender-stop',
  kind: 'operation',
  target_name: 'Blender',
  title: 'Stop workspace',
  state: 'attention',
  outcome: 'blocked',
  summary: 'Stop could not be confirmed.',
  diagnostic: 'Unknown outcome; intervention required',
  operation_ids: ['op'],
  created_at: new Date().toISOString(),
  ...patch,
})
const data = (activities: RunnerActivity[] = []): RunnerStorage =>
  buildRunnerStorage({
    runner_id: 'r',
    operations: [
      buildStorageOperation({
        task_id: 'op',
        target: 'ws',
        task__status: 'failed',
        task__error: 'Unknown outcome',
        phase: 'intervention',
        deliveries: 1,
      }),
    ],
    activities,
  })
const deletion = (phase: string, can_cancel = false): DeletionRequest =>
  buildDeletionRequest({
    id: phase,
    phase,
    can_cancel,
    diagnostic: 'Server diagnostic',
    target_id: 'image',
    approval: buildDeletionGraph({
      fingerprint: 'f',
      counts: { images: 1, workspaces: 0 },
      images: [
        { id: 'image', name: 'Saved image', owner_id: null, owner_label: '', runner_id: 'r' },
      ],
    }),
    fingerprint: 'f',
  })
const mountList = (storage = data(), deletions: DeletionRequest[] = [], busy = false) =>
  mount(RunnerActivityList, {
    props: { data: storage, deletions, busy },
    global: {
      stubs: {
        RunnerOperationsPanel: {
          name: 'RunnerOperationsPanel',
          props: ['operations', 'diagnostic'],
          emits: ['changed'],
          template: '<button @click="$emit(\'changed\')">Check status</button>',
        },
      },
    },
  })

it('shows one unresolved workflow and hides handled failures in history', async () => {
  const w = mountList(
    data([
      activity(),
      activity({
        id: 'capture',
        kind: 'capture',
        target_name: 'OpenCuria 3',
        title: 'Save workspace as image',
        state: 'history',
        outcome: 'resolved',
        summary: 'Interrupted operation closed. Existing resources were kept.',
        operation_ids: [],
      }),
    ]),
  )
  expect(w.get('[aria-label="Needs attention"]').findAll('article')).toHaveLength(1)
  expect(w.text()).toContain('Blender')
  expect(w.text()).not.toContain('OpenCuria 3')
  expect(w.text()).not.toContain('intervention')
  const panel = w.findComponent({ name: 'RunnerOperationsPanel' })
  expect(panel.props('operations')).toHaveLength(1)
  await present(w.findAll('button').find((button) => button.text() === 'History (1)')).trigger(
    'click',
  )
  await flushPromises()
  expect(w.get('[aria-label="History"]').text()).toContain('OpenCuria 3')
  expect(w.get('[aria-label="History"]').text()).toContain('Handled')
  expect(w.get('[aria-label="History"]').text()).not.toContain('Check status')
  await present(w.findAll('button').find((button) => button.text() === 'Check status')).trigger(
    'click',
  )
  expect(w.emitted('changed')).toEqual([[]])
  w.unmount()
})

it('gates cancellation on server permission and busy state and reviews changed deletion', async () => {
  const w = mountList(
    data([
      activity({ id: 'waiting', kind: 'deletion', state: 'active', operation_ids: [] }),
      activity({
        id: 'reconfirmation_required',
        kind: 'deletion',
        target_name: 'Saved image',
        operation_ids: [],
      }),
    ]),
    [deletion('waiting', true), deletion('reconfirmation_required')],
    true,
  )
  const button = (text: string) =>
    present(w.findAll('button').find((button) => button.text() === text))
  await button('Cancel request').trigger('click')
  await button('Review deletion').trigger('click')
  expect(w.emitted('cancel')).toBeUndefined()
  expect(w.emitted('review')).toBeUndefined()
  await w.setProps({ busy: false })
  await button('Cancel request').trigger('click')
  await button('Review deletion').trigger('click')
  expect(w.emitted('cancel')).toEqual([['waiting']])
  expect(w.emitted('review')).toEqual([
    [{ target_type: 'image', target_id: 'image' }, 'Saved image'],
  ])
  w.unmount()
})

it('keeps terminal failures and suppressed restarts in collapsed history', async () => {
  const w = mountList(
    data([
      activity({
        state: 'history',
        outcome: 'failed',
        operation_ids: [],
        diagnostic: 'Restart was suppressed for this interrupted capture.',
      }),
    ]),
  )
  expect(w.find('[aria-label="Needs attention"]').exists()).toBe(false)
  await present(w.findAll('button').find((button) => button.text() === 'History (1)')).trigger(
    'click',
  )
  await flushPromises()
  expect(w.text()).toContain('Failed')
  expect(w.text()).not.toContain('Restart was suppressed')
  await present(w.findAll('button').find((button) => button.text() === 'Details')).trigger('click')
  await flushPromises()
  expect(w.text()).toContain('Restart was suppressed')
  expect(w.text()).not.toContain('Check status')
  w.unmount()
})
