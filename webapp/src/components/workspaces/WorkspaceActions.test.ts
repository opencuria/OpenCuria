import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import WorkspaceActions from './WorkspaceActions.vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import type { Runner } from '@opencuria/client/types/runners'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'
import { documentElement, nth } from '@/components/queries.fixtures'

const mocks = vi.hoisted(() => ({
  isWorkspaceTransitioning: vi.fn(),
  getWorkspaceTransitionLabel: vi.fn(),
  stopWorkspace: vi.fn(),
  resumeWorkspace: vi.fn(),
  removeWorkspace: vi.fn(),
  showEdit: vi.fn(),
  auth: { isAdmin: true, isInstanceAdmin: false },
  runners: [] as Runner[],
}))
vi.mock('@/stores/workspaces', () => ({ useWorkspaceStore: () => mocks }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => mocks.auth }))
vi.mock('@/stores/runners', () => ({
  useRunnerStore: () => ({ runnerById: (id: string) => mocks.runners.find((r) => r.id === id) }),
}))
vi.mock('./EditWorkspaceDialog.vue', () => ({
  default: {
    name: 'EditWorkspaceDialog',
    setup(_: unknown, { expose }: { expose: (methods: object) => void }) {
      expose({ show: mocks.showEdit })
    },
    template: '<div />',
  },
}))

function makeWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return buildWorkspace({
    qemu_disk_size_gb: 50,
    last_activity_at: '2026-04-01T10:00:00.000Z',
    created_at: '2026-04-01T10:00:00.000Z',
    updated_at: '2026-04-01T10:00:00.000Z',
    ...overrides,
  })
}

const mounted: ReturnType<typeof mount>[] = []
function mountActions(overrides: Partial<Workspace> = {}, hideDestructive = false) {
  const onClick = vi.fn()
  const wrapper = mount(WorkspaceActions, {
    props: { workspace: makeWorkspace(overrides), hideDestructive, onClick },
    attachTo: document.body,
  })
  mounted.push(wrapper)
  return { wrapper, onClick }
}
async function openMenu(wrapper: ReturnType<typeof mount>) {
  await wrapper.get('button[title="More workspace actions"]').trigger('keydown', { key: 'Enter' })
  await flushPromises()
}
/** Press the confirm button of the removal dialog. */
async function confirmRemoval() {
  await flushPromises()
  documentElement('[data-testid="remove-workspace-confirm"]').click()
  await flushPromises()
}
function menuItem(label: string) {
  const element = [...document.querySelectorAll('[role="menuitem"]')].find(
    (item) => item.textContent.trim() === label,
  )
  expect(element, `Menu item: ${label}`).toBeTruthy()
  return new DOMWrapper(element)
}

describe('WorkspaceActions menu', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.auth.isAdmin = true
    mocks.runners = []
    mocks.isWorkspaceTransitioning.mockReturnValue(false)
    mocks.getWorkspaceTransitionLabel.mockReturnValue('')
  })
  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => {
      wrapper.unmount()
    })
    vi.restoreAllMocks()
  })
  it('F075 offers failed-deletion retry to ordinary users', async () => {
    mocks.auth.isAdmin = false
    const { wrapper } = mountActions({ status: 'delete_failed' })
    await openMenu(wrapper)
    const retry = menuItem('Retry removal')
    expect(retry.attributes('data-disabled')).toBeUndefined()
    await retry.trigger('click')
    await confirmRemoval()
    expect(mocks.removeWorkspace).toHaveBeenCalledExactlyOnceWith('workspace-1')
  })
  it('F076 permits queued offline removal while blocking runner-dependent actions', async () => {
    const { wrapper } = mountActions({ runner_online: false })
    expect(wrapper.get('button[title="Runner offline"]').attributes('disabled')).toBeDefined()
    await openMenu(wrapper)
    expect(menuItem('Edit workspace').attributes('data-disabled')).toBeDefined()
    const remove = menuItem('Remove workspace')
    expect(remove.attributes('data-disabled')).toBeUndefined()
    await remove.trigger('click')
    await confirmRemoval()
    expect(mocks.removeWorkspace).toHaveBeenCalledExactlyOnceWith('workspace-1')
    expect(mocks.resumeWorkspace).not.toHaveBeenCalled()
  })
  it('F077 hides controls for a fully deleted workspace', () => {
    mocks.isWorkspaceTransitioning.mockReturnValue(true)
    const { wrapper } = mountActions({ status: 'deleted' })
    expect(wrapper.find('button').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Working')
  })
  it('F078 explains offline automatic recovery without administrator acknowledgment', async () => {
    mocks.auth.isAdmin = false
    const { wrapper } = mountActions({ runner_online: false, intervention_required: true })
    await openMenu(wrapper)
    expect(document.body.textContent).toContain('Recovery continues when it reconnects')
    expect(menuItem('Remove workspace').attributes('data-disabled')).toBeDefined()
    expect(document.body.textContent).not.toContain('administrator')
    expect(document.body.textContent).not.toContain('View recovery status')
  })
  it('requires confirmation before removing a workspace', async () => {
    const { wrapper } = mountActions()
    await openMenu(wrapper)
    await menuItem('Remove workspace').trigger('click')
    await flushPromises()
    expect(documentElement('[data-testid="remove-workspace-dialog"]').textContent).toContain(
      'This action cannot be undone.',
    )
    expect(mocks.removeWorkspace).not.toHaveBeenCalled()
    await confirmRemoval()
    expect(mocks.removeWorkspace).toHaveBeenCalledWith('workspace-1')
  })
  it('blocks capture when stopped credentials remain on disk', async () => {
    const { wrapper } = mountActions({ status: 'stopped', credentials_present: true })
    await openMenu(wrapper)
    const capture = menuItem('Capture image')
    expect(capture.attributes('data-disabled')).toBeDefined()
    expect(capture.attributes('title')).toContain('Credentials are still on disk')
    await capture.trigger('click')
    expect(wrapper.emitted('captureImage')).toBeUndefined()
  })
  it('allows capture of a stopped workspace after credentials have been removed', async () => {
    const { wrapper } = mountActions({ status: 'stopped' })
    await openMenu(wrapper)
    expect(menuItem('Capture image').attributes('data-disabled')).toBeUndefined()
    await menuItem('Capture image').trigger('click')
    expect(wrapper.emitted('captureImage')).toHaveLength(1)
  })
  it('shows a single pending action and disables menu actions during transitions', async () => {
    mocks.isWorkspaceTransitioning.mockReturnValue(true)
    mocks.getWorkspaceTransitionLabel.mockReturnValue('Stopping')
    const { wrapper } = mountActions()
    expect(wrapper.findAll('button')).toHaveLength(2)
    expect(wrapper.get('button[title="Stopping"]').attributes('disabled')).toBeDefined()
    await openMenu(wrapper)
    expect(menuItem('Capture image').attributes('data-disabled')).toBeDefined()
    expect(menuItem('Edit workspace').attributes('data-disabled')).toBeDefined()
  })
  it('links admins to runner activity while keeping lifecycle actions blocked', async () => {
    const event = vi.fn()
    window.addEventListener('opencuria:open-settings', event)
    try {
      const { wrapper } = mountActions({ intervention_required: true })
      await openMenu(wrapper)
      expect(menuItem('Capture image').attributes('data-disabled')).toBeDefined()
      await menuItem('View recovery status').trigger('click')
      expect(nth(event.mock.calls, 0)[0].detail).toEqual({
        tab: 'runners',
        runnerId: 'runner-1',
        runnerActivity: true,
      })
    } finally {
      window.removeEventListener('opencuria:open-settings', event)
    }
  })
  it('hides the recovery status of an instance runner from organization admins', async () => {
    mocks.runners = [buildRunner({ id: 'runner-1', organization_id: null })]
    const { wrapper } = mountActions({ intervention_required: true })
    await openMenu(wrapper)
    expect(document.body.textContent).toContain('Checking the interrupted operation')
    expect(document.body.textContent).not.toContain('View recovery status')
  })
  it('respects the hidden destructive actions setting', async () => {
    const { wrapper } = mountActions({}, true)
    expect(wrapper.find('button[title="Stop workspace"]').exists()).toBe(false)
    await openMenu(wrapper)
    expect(document.body.textContent).not.toContain('Remove workspace')
    expect(document.body.textContent).not.toContain('Reset workspace')
    expect(menuItem('Capture image').exists()).toBe(true)
  })
  it('shows no controls to members who may not manage the workspace', () => {
    for (const access of ['previews', 'use'] as const) {
      const { wrapper } = mountActions({ access })
      expect(wrapper.find('button[title="More workspace actions"]').exists()).toBe(false)
      expect(wrapper.find('button[title="Stop workspace"]').exists()).toBe(false)
    }
  })
  it('lets managers run the lifecycle but leaves image captures to the owner', async () => {
    const { wrapper } = mountActions({ access: 'manage', base_image: null })
    expect(wrapper.find('button[title="Stop workspace"]').exists()).toBe(true)
    await openMenu(wrapper)
    expect(menuItem('Edit workspace').attributes('data-disabled')).toBeUndefined()
    expect(document.body.textContent).not.toContain('Capture image')
    expect(menuItem('Remove workspace').exists()).toBe(true)
  })
})
