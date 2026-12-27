/**
 * Notification / toast store.
 *
 * Facade over vue-sonner so consuming stores keep a stable API.
 */

import { defineStore } from 'pinia'
import { toast } from 'vue-sonner'

export type NotificationType = 'success' | 'error' | 'warning' | 'info'

/** Inline toast button, e.g. Undo. */
export interface NotificationAction {
  label: string
  /** Preventing the default keeps the toast. */
  onClick: (event: MouseEvent) => void
}

/** Optional parts of a toast; the duration defaults to five seconds. */
interface NotificationDetails {
  /** Replaces the toast shown under the same id; `dismiss` takes it away. */
  id?: string
  message?: string | undefined
  duration?: number
  action?: NotificationAction | undefined
  /** For a toast that stays: the usual place covers the composer. */
  position?: 'top-center'
}

export const useNotificationStore = defineStore('notifications', () => {
  function add(type: NotificationType, title: string, details: NotificationDetails = {}): void {
    const { id, message, duration = 5000, action, position } = details
    const options = {
      ...(id ? { id } : {}),
      ...(message ? { description: message } : {}),
      duration,
      ...(action ? { action } : {}),
      ...(position ? { position } : {}),
    }

    toast[type](title, options)
  }

  function success(title: string, message?: string, action?: NotificationAction): void {
    add('success', title, { message, duration: action ? 8000 : 5000, action })
  }

  function error(title: string, message?: string): void {
    add('error', title, { message, duration: 8000 })
  }

  function warning(title: string, message?: string): void {
    add('warning', title, { message })
  }

  function info(title: string, message?: string): void {
    add('info', title, { message })
  }

  function dismiss(id: string): void {
    toast.dismiss(id)
  }

  return { add, dismiss, success, error, warning, info }
})
