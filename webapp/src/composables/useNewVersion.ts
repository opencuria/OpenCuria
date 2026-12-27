/**
 * Says once when the server runs another version than this tab was loaded from.
 * A server changes its version only by restarting, so the check follows the
 * reconnect; the return to a long hidden tab covers whatever that missed.
 * Reloading stays the user's decision.
 */
import { onMounted, onUnmounted } from 'vue'
import { DEVELOPMENT_VERSION } from '@opencuria/chat-core/runnerUpdate'
import { getServerVersion } from '@/services/instance.api'
import { onReconnect } from '@/services/socket'
import { useNotificationStore } from '@/stores/notifications'

const NOTIFICATION_ID = 'new-version'
const RECHECK_AFTER_MS = 60 * 60 * 1000

function isRelease(version: string | undefined): version is string {
  return Boolean(version) && version !== DEVELOPMENT_VERSION
}

export function useNewVersion(): void {
  const own = import.meta.env.VITE_OPENCURIA_VERSION
  if (!isRelease(own)) return
  const notifications = useNotificationStore()
  let announced: string = own
  let checkedAt = Date.now()

  async function check(): Promise<void> {
    let version: string
    try {
      version = (await getServerVersion()).version
    } catch {
      return // Away again; its return asks once more.
    }
    checkedAt = Date.now()
    if (!isRelease(version) || version === announced) return
    announced = version
    if (version === own) {
      notifications.dismiss(NOTIFICATION_ID)
      return
    }
    notifications.add('info', 'New version available', {
      id: NOTIFICATION_ID,
      duration: Infinity,
      position: 'top-center',
      action: {
        label: 'Reload',
        onClick: (event) => {
          // It stays when the page asks to save files first and the user does.
          event.preventDefault()
          window.location.reload()
        },
      },
    })
  }

  function onVisible(): void {
    if (document.visibilityState === 'visible' && Date.now() - checkedAt > RECHECK_AFTER_MS)
      void check()
  }

  let offReconnect: (() => void) | undefined
  onMounted(() => {
    offReconnect = onReconnect(() => void check())
    document.addEventListener('visibilitychange', onVisible)
  })
  onUnmounted(() => {
    offReconnect?.()
    document.removeEventListener('visibilitychange', onVisible)
    notifications.dismiss(NOTIFICATION_ID)
  })
}
