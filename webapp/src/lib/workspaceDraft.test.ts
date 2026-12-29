import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  clearWorkspaceDrafts,
  getActiveWorkspaceDraftId,
  readWorkspaceDraft,
  saveWorkspaceDraft,
} from './workspaceDraft'
import { STORED_FAMILIES, readStored, storedFamilyKey, writeStored } from '@/lib/browserStorage'
import { present } from '@/components/queries.fixtures'

/** How long an unsent workspace draft is kept (workspaceDraft.ts). */
const WORKSPACE_DRAFT_TTL_MS = 60 * 60 * 1000

const draftKey = (id: string) => storedFamilyKey(STORED_FAMILIES.workspaceDraft, id)

const identity = { userId: 7, organizationId: 'org-a' }
const fields = {
  mode: 'create' as const,
  name: 'Build workspace',
  credentialIds: ['cred-1'],
  pluginIds: ['plugin-1'],
  imageValue: 'definition:image-1',
}

afterEach(() => {
  clearWorkspaceDrafts()
  vi.restoreAllMocks()
})

describe('workspace draft persistence', () => {
  it('stores only typed configuration metadata and restores it across a recreated reader', () => {
    const saved = saveWorkspaceDraft(fields, identity, '/workspaces')
    expect(saved.error).toBeUndefined()
    expect(getActiveWorkspaceDraftId()).toBe(saved.id)
    const raw = present(readStored(draftKey(saved.id)))
    expect(raw).toContain('plugin-1')
    expect(raw).not.toContain('secret')
    expect(raw).not.toContain('token')
    expect(readWorkspaceDraft(saved.id, identity)).toMatchObject({
      status: 'ok',
      draft: { fields, returnPath: '/workspaces' },
    })
  })

  it('rejects invalid numeric bounds, duplicate references, and malformed shapes on save', () => {
    expect(saveWorkspaceDraft({ ...fields, qemuVcpus: 0 }, identity, '/').error).toContain(
      'invalid configuration',
    )
    expect(
      saveWorkspaceDraft({ ...fields, pluginIds: ['plugin-1', 'plugin-1'] }, identity, '/').error,
    ).toContain('invalid configuration')
    expect(
      saveWorkspaceDraft({ ...fields, workspaceId: 'workspace-1' }, identity, 'https://evil.test')
        .error,
    ).toBeTruthy()
  })

  it('rejects expired, identity-mismatched, malformed and absent drafts', () => {
    const saved = saveWorkspaceDraft(fields, identity, '/')
    const key = draftKey(saved.id)
    const item = JSON.parse(present(readStored(key)))
    item.createdAt = Date.now() - WORKSPACE_DRAFT_TTL_MS - 1
    writeStored(key, JSON.stringify(item))
    expect(readWorkspaceDraft(saved.id, identity).status).toBe('expired')
    const next = saveWorkspaceDraft(fields, identity, '/')
    expect(readWorkspaceDraft(next.id, { userId: 8, organizationId: 'org-a' }).status).toBe(
      'identity-mismatch',
    )
    const malformedId = 'malformed'
    writeStored(draftKey(malformedId), '{')
    expect(readWorkspaceDraft(malformedId, identity).status).toBe('invalid')
    expect(readWorkspaceDraft('missing', identity).status).toBe('missing')
  })

  it('discards a draft that still lists repositories to clone', () => {
    // Saved before workspaces stopped cloning repositories; it is not restored.
    const saved = saveWorkspaceDraft(fields, identity, '/')
    const key = draftKey(saved.id)
    const item = JSON.parse(present(readStored(key)))
    item.fields.repos = ['https://github.com/acme/api']
    writeStored(key, JSON.stringify(item))

    expect(readWorkspaceDraft(saved.id, identity).status).toBe('invalid')
    expect(readStored(key)).toBeNull()
  })

  it('keeps nothing behind when the browser storage refuses or fails', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })
    expect(saveWorkspaceDraft(fields, identity, '/')).toEqual({
      id: '',
      error: expect.stringContaining('could not be saved') as unknown,
    })
    vi.restoreAllMocks()
    expect(getActiveWorkspaceDraftId()).toBeNull()

    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    expect(readWorkspaceDraft('draft-1', identity).status).toBe('storage-error')
    expect(getActiveWorkspaceDraftId()).toBeNull()
  })

  it('refuses arbitrary routes, untyped fields, and anonymous identities', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    expect(saveWorkspaceDraft(fields, identity, 'https://evil.test').error).toBeTruthy()
    // A caller's object can carry more than the draft fields; none of it is stored.
    const withSecret = { ...fields, secret: 'never persist' }
    expect(saveWorkspaceDraft(withSecret, identity, '/').error).toContain('invalid configuration')
    expect(setItem).not.toHaveBeenCalled()
    expect(saveWorkspaceDraft(fields, { userId: '', organizationId: '' }, '/').error).toContain(
      'Sign in',
    )
  })
})
