import { beforeEach, expect, it, vi } from 'vitest'
import { STORED, readStored, writeStored } from './browserStorage'
import { chatDrafts, clearChatDrafts } from './chatDrafts'

const CHAT = { workspaceId: 'ws-1', sessionId: 'chat' }
const NEW_CHAT = { workspaceId: 'ws-1', harnessId: 'codex' } as const

beforeEach(clearChatDrafts)

it('keeps the drafts over a reload of the page', async () => {
  chatDrafts.save(CHAT, 'half a thought')
  chatDrafts.save(NEW_CHAT, 'a new one')
  vi.resetModules()
  const reloaded = await import('./chatDrafts')
  expect(reloaded.chatDrafts.load(CHAT)).toBe('half a thought')
  expect(reloaded.chatDrafts.load(NEW_CHAT)).toBe('a new one')
})

it('forgets all of them, and nothing else, for the next user of the tab', () => {
  chatDrafts.save(CHAT, 'half a thought')
  chatDrafts.save(NEW_CHAT, 'a new one')
  writeStored(STORED.chatSide, 'left')
  clearChatDrafts()
  expect(chatDrafts.load(CHAT)).toBe('')
  expect(chatDrafts.load(NEW_CHAT)).toBe('')
  expect(readStored(STORED.chatSide)).toBe('left')
})
