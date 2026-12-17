import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { disconnect as disconnectSocket } from '@/services/socket'

/** Sign out of this or every device, then leave the app for the login page. */
export function useSignOut() {
  const authStore = useAuthStore()
  const router = useRouter()

  async function leave(): Promise<void> {
    disconnectSocket()
    await router.push('/login')
  }

  /** This device only; signs out here even when the server cannot be reached. */
  async function signOut(): Promise<void> {
    await authStore.logout()
    await leave()
  }

  /** Every device, this one included; throws, still signed in, when the server refuses. */
  async function signOutEverywhere(): Promise<void> {
    await authStore.logoutEverywhere()
    await leave()
  }

  return { signOut, signOutEverywhere }
}
