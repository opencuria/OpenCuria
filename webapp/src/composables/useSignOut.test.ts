import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { composableHost } from './composableHost.fixtures'
import { useSignOut } from './useSignOut'
import { disconnect } from '@/services/socket'

const auth = {
  logout: vi.fn(() => Promise.resolve()),
  logoutEverywhere: vi.fn(() => Promise.resolve()),
}
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/services/socket', () => ({ disconnect: vi.fn() }))

async function setup() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/login', component: { template: '<div />' } },
    ],
  })
  await router.push('/')
  let result!: ReturnType<typeof useSignOut>
  mount(
    composableHost(() => {
      result = useSignOut()
    }),
    { global: { plugins: [router] } },
  )
  return { router, ...result }
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('useSignOut', () => {
  it('signs this device out, drops the live connection and opens the login', async () => {
    const { router, signOut } = await setup()
    await signOut()
    expect(auth.logout).toHaveBeenCalledOnce()
    expect(auth.logoutEverywhere).not.toHaveBeenCalled()
    expect(disconnect).toHaveBeenCalledOnce()
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('signs out everywhere the same way', async () => {
    const { router, signOutEverywhere } = await setup()
    await signOutEverywhere()
    expect(auth.logoutEverywhere).toHaveBeenCalledOnce()
    expect(auth.logout).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('stays when signing out everywhere fails', async () => {
    auth.logoutEverywhere.mockRejectedValueOnce(new Error('offline'))
    const { router, signOutEverywhere } = await setup()
    await expect(signOutEverywhere()).rejects.toThrow('offline')
    await flushPromises()
    expect(disconnect).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/')
  })
})
