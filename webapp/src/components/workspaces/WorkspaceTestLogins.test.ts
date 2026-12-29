import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import WorkspaceTestLogins from './WorkspaceTestLogins.vue'
import { workspaceTestLogins } from '@/services/logins.api'

vi.mock('@/services/logins.api', () => ({ workspaceTestLogins: vi.fn() }))

const files = [
  {
    path: '/workspace/app/.opencuria/test-logins.json',
    logins: [
      {
        name: 'Admin',
        origin: 'http://localhost:5173',
        username: 'admin@example.com',
        password: 'admin',
        note: '',
      },
    ],
    errors: [],
  },
]
const stubs = {
  LoadingSpinner: { template: '<div data-testid="spinner" />' },
  LoginList: {
    name: 'LoginList',
    props: { testLogins: Array, showPaths: Boolean },
    template: '<div data-testid="list" />',
  },
}

function mountLogins() {
  return mount(WorkspaceTestLogins, { props: { workspaceId: 'ws-1' }, global: { stubs } })
}

describe('WorkspaceTestLogins', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("lists every app's test logins with their files", async () => {
    vi.mocked(workspaceTestLogins).mockResolvedValue({ origin: null, files })
    const wrapper = mountLogins()
    expect(wrapper.find('[data-testid="spinner"]').exists()).toBe(true)

    await flushPromises()

    expect(workspaceTestLogins).toHaveBeenCalledWith('ws-1')
    expect(wrapper.findComponent({ name: 'LoginList' }).props()).toEqual({
      testLogins: files,
      showPaths: true,
    })
  })

  it('says where test logins go while there are none', async () => {
    vi.mocked(workspaceTestLogins).mockResolvedValue({ origin: null, files: [] })
    const wrapper = mountLogins()

    await flushPromises()

    expect(wrapper.get('[data-testid="workspace-test-logins-empty"]').text()).toContain(
      '.opencuria/test-logins.json',
    )
  })

  it('shows why the logins could not be read', async () => {
    vi.mocked(workspaceTestLogins).mockRejectedValue(new Error('The workspace did not answer'))
    const wrapper = mountLogins()

    await flushPromises()

    expect(wrapper.get('[data-testid="workspace-test-logins-error"]').text()).toBe(
      'The workspace did not answer',
    )
  })
})
