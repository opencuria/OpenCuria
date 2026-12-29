import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { toast } from 'vue-sonner'

import { useNotificationStore } from './notifications'

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
    dismiss: vi.fn(),
  },
}))

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('notification store', () => {
  it('shows each kind of toast with its message and duration', () => {
    const store = useNotificationStore()
    store.success('Saved', 'All good')
    store.error('Failed', 'Disk full')
    store.warning('Careful')
    store.info('FYI', 'Runner updated')
    expect(toast.success).toHaveBeenCalledWith('Saved', { description: 'All good', duration: 5000 })
    expect(toast.error).toHaveBeenCalledWith('Failed', { description: 'Disk full', duration: 8000 })
    expect(toast.warning).toHaveBeenCalledWith('Careful', { duration: 5000 })
    expect(toast.info).toHaveBeenCalledWith('FYI', {
      description: 'Runner updated',
      duration: 5000,
    })
  })

  it('keeps a toast with an action longer', () => {
    const store = useNotificationStore()
    const action = { label: 'Undo', onClick: vi.fn() }
    store.success('Archived', undefined, action)
    expect(toast.success).toHaveBeenCalledWith('Archived', { duration: 8000, action })
  })

  it('passes explicit details through add', () => {
    const store = useNotificationStore()
    store.add('warning', 'Quota', { message: '', duration: 1000 })
    expect(toast.warning).toHaveBeenCalledWith('Quota', { duration: 1000 })
  })

  it('replaces and dismisses a toast by its id', () => {
    const store = useNotificationStore()
    store.add('info', 'New version', { id: 'version', duration: Infinity })
    expect(toast.info).toHaveBeenCalledWith('New version', { id: 'version', duration: Infinity })
    store.dismiss('version')
    expect(toast.dismiss).toHaveBeenCalledWith('version')
  })
})
