import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { Runner } from '@opencuria/client/types/runners'
import { buildRunner, buildRunnerSystemMetrics } from '@opencuria/client/types/runners.fixtures'

import { getRunnerMetricsHistory, getRunnerMetricsLatest } from '@/services/runners.api'
import { useAuthStore } from '@/stores/auth'
import RunnerCard from './RunnerCard.vue'

vi.mock('@/services/runners.api', () => ({
  getRunnerMetricsLatest: vi.fn(),
  getRunnerMetricsHistory: vi.fn(),
}))

const GIB = 1024 ** 3
const stubs = {
  EditRunnerResourcesDialog: { template: '<div data-testid="edit-resources" />' },
  SparklineChart: { name: 'SparklineChart', props: ['data'], template: '<svg />' },
}

function mountCard(overrides: Partial<Runner> = {}) {
  return mount(RunnerCard, {
    props: { runner: buildRunner({ id: 'abcdef1234', name: '', ...overrides }) },
    global: { stubs },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers()
  vi.mocked(getRunnerMetricsLatest).mockReset()
  vi.mocked(getRunnerMetricsHistory).mockReset()
  vi.mocked(getRunnerMetricsLatest).mockResolvedValue(
    buildRunnerSystemMetrics({
      cpu_usage_percent: 42.25,
      ram_used_bytes: 12 * GIB,
      ram_total_bytes: 16 * GIB,
      disk_used_bytes: 95 * GIB,
      disk_total_bytes: 100 * GIB,
    }),
  )
  vi.mocked(getRunnerMetricsHistory).mockResolvedValue([
    buildRunnerSystemMetrics({ cpu_usage_percent: 10 }),
    buildRunnerSystemMetrics({ cpu_usage_percent: 63.4 }),
  ])
})

// A mounted card keeps listening to the page's visibility.
enableAutoUnmount(afterEach)
afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('RunnerCard', () => {
  it('shows the live usage of an online runner and polls it every minute', async () => {
    const wrapper = mountCard()
    await flushPromises()
    expect(wrapper.text()).toContain('abcdef12')
    expect(wrapper.text()).toContain('42.3%')
    expect(wrapper.text()).toContain('75%')
    expect(wrapper.text()).toContain('12.0 GB / 16.0 GB')
    expect(wrapper.text()).toContain('95%')
    expect(wrapper.find('.bg-destructive').exists()).toBe(true)
    expect(wrapper.find('.bg-warning').exists()).toBe(true)
    expect(wrapper.find('.bg-success').exists()).toBe(true)
    expect(wrapper.text()).toContain('Max: 63%')
    expect(wrapper.getComponent(stubs.SparklineChart).props('data')).toEqual([10, 63.4])
    expect(getRunnerMetricsLatest).toHaveBeenCalledWith('abcdef1234')
    vi.advanceTimersByTime(60_000)
    expect(getRunnerMetricsLatest).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    vi.advanceTimersByTime(120_000)
    expect(getRunnerMetricsLatest).toHaveBeenCalledTimes(2)
  })

  it('reads no metrics while the page is hidden', async () => {
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    mountCard()
    await flushPromises()
    visibility.mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    vi.advanceTimersByTime(300_000)
    expect(getRunnerMetricsLatest).toHaveBeenCalledTimes(1)
    visibility.mockReturnValue('visible')
    document.dispatchEvent(new Event('visibilitychange'))
    expect(getRunnerMetricsLatest).toHaveBeenCalledTimes(2)
  })

  it('reads no metrics from an offline runner and says when it was last seen', async () => {
    const wrapper = mountCard({ status: 'offline', disconnected_at: '2026-01-01T00:00:00Z' })
    await flushPromises()
    expect(getRunnerMetricsLatest).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Last seen')
    expect(wrapper.text()).not.toContain('CPU')
    expect(mountCard({ status: 'offline' }).text()).toContain('Never connected')
  })

  it('names the version for everyone and the update only for who manages the runner', () => {
    const seen = mountCard({ version: '1.4' })
    expect(seen.get('[data-testid="runner-version"]').text()).toContain('Version 1.4')
    expect(seen.find('[data-testid="runner-update"]').exists()).toBe(false)
    expect(mountCard().find('[data-testid="runner-version"]').exists()).toBe(false)
    const managed = mountCard({
      status: 'offline',
      version: '1.4',
      update: {
        available: '1.5',
        state: '',
        target: null,
        reason: null,
        too_old: false,
        can_update: true,
        auto_update: false,
      },
    })
    expect(managed.get('[data-testid="runner-update"]').text()).toContain('Update to 1.5')
  })

  it('keeps quiet while a runner has no metrics yet', async () => {
    vi.mocked(getRunnerMetricsLatest).mockRejectedValue(new Error('No metrics'))
    const wrapper = mountCard()
    await flushPromises()
    expect(wrapper.text()).toContain('Connected')
    expect(wrapper.text()).not.toContain('CPU')
  })

  it('lets admins edit resources and opens the runner by name', async () => {
    const auth = useAuthStore()
    expect(mountCard().find('[data-testid="edit-resources"]').exists()).toBe(false)
    auth.organizations = [{ id: 'org', name: 'Org', slug: 'org', role: 'admin', created_at: '' }]
    auth.activeOrganizationId = 'org'
    const wrapper = mountCard({ name: 'gpu-box' })
    expect(wrapper.find('[data-testid="edit-resources"]').exists()).toBe(true)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'gpu-box')
      ?.trigger('click')
    expect(wrapper.emitted('select')).toHaveLength(1)
  })

  it('shows organization admins an instance runner read-only with its usage', async () => {
    const auth = useAuthStore()
    auth.organizations = [{ id: 'org', name: 'Org', slug: 'org', role: 'admin', created_at: '' }]
    auth.activeOrganizationId = 'org'
    const wrapper = mountCard({ name: 'shared-box', organization_id: null })
    await flushPromises()
    expect(wrapper.text()).toContain('Instance')
    expect(wrapper.text()).toContain('42.3%')
    expect(wrapper.find('[data-testid="edit-resources"]').exists()).toBe(false)
    expect(wrapper.findAll('button').some((button) => button.text() === 'shared-box')).toBe(false)

    auth.user = {
      id: 1,
      email: 'root@example.test',
      first_name: '',
      last_name: '',
      is_instance_admin: true,
      has_password: true,
    }
    const managed = mountCard({ name: 'shared-box', organization_id: null })
    expect(managed.find('[data-testid="edit-resources"]').exists()).toBe(true)
    expect(managed.findAll('button').some((button) => button.text() === 'shared-box')).toBe(true)
  })
})
