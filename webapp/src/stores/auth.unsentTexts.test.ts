/** Whose unsent texts a browser tab offers in its composers. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import { ApiRequestError } from '@opencuria/client/api'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import { chatDrafts } from '@/lib/chatDrafts'
import { endAllSessions, getMe, login, logout, refresh } from '@/services/auth.api'
import { useAuthStore } from './auth'
import { useUnsentMessageStore } from './unsentMessages'

vi.mock('@/services/auth.api', () => ({
  endAllSessions: vi.fn(),
  getMe: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  refresh: vi.fn(),
}))

const CHAT = newChatOf('shared-ws')
const DRAFT = { workspaceId: 'shared-ws', sessionId: null, harnessId: 'native' } as const
const away = new ApiRequestError(502, 'The server answered with error 502.')

async function signIn(id: number) {
  vi.mocked(login).mockResolvedValue({ access_token: `access-${String(id)}`, refresh_token: 'r' })
  vi.mocked(getMe).mockResolvedValue({
    ...{ id, email: 'ada@example.test', first_name: '', last_name: '' },
    ...{ is_instance_admin: false, has_password: true, organizations: [] },
  })
  const auth = useAuthStore()
  await auth.login('ada@example.test', 'secret')
  return auth
}

/** A message that did not get through, and a draft in another chat's composer. */
async function write(): Promise<void> {
  const sent = useUnsentMessageStore().deliver(CHAT, { prompt: 'Unsent' }, () =>
    Promise.reject(away),
  )
  await expect(sent).rejects.toBe(away)
  chatDrafts.save(DRAFT, 'Typed')
}

/** What a page of this tab offers; a new page starts without memory. */
function offered(): string[] {
  setActivePinia(createPinia())
  return [useUnsentMessageStore().takeBack(CHAT).text, chatDrafts.load(DRAFT)]
}

/** The server ends the session while nobody uses the tab. */
async function expireSession(): Promise<void> {
  setActivePinia(createPinia())
  writeStored(STORED.accessToken, 'unreadable, so expired')
  vi.mocked(refresh).mockRejectedValueOnce(new ApiRequestError(401, 'Session ended'))
  await useAuthStore().initialize()
  expect(readStored(STORED.accessToken)).toBeNull()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('unsent texts', () => {
  it.each(['logout', 'logoutEverywhere'] as const)('are forgotten by %s', async (signOut) => {
    const auth = await signIn(1)
    await write()
    await auth[signOut]()
    expect(vi.mocked(signOut === 'logout' ? logout : endAllSessions)).toHaveBeenCalledOnce()
    expect(offered()).toEqual(['', ''])
  })

  it('stay with a message whose answer comes after the sign-out', async () => {
    const auth = await signIn(1)
    let fail!: (e: unknown) => void
    const sent = useUnsentMessageStore().deliver(
      CHAT,
      { prompt: 'On its way' },
      () => new Promise((_resolve, reject) => (fail = reject)),
    )
    await auth.logout()
    fail(away)
    await expect(sent).rejects.toBe(away)
    expect(useUnsentMessageStore().takeBack(CHAT).text).toBe('')
    expect(offered()).toEqual(['', ''])
  })

  it('outlive an expired session of the same user', async () => {
    await signIn(1)
    await write()
    await expireSession()
    await signIn(1)
    expect(offered()).toEqual(['Unsent', 'Typed'])
  })

  it('never reach another user who signs in after the session expired', async () => {
    await signIn(1)
    await write()
    await expireSession()
    await signIn(2)
    expect(offered()).toEqual(['', ''])
  })
})
