import { useAuthStore } from '@/stores/auth'

/**
 * Sign out of this or every device, then load the login page anew, so nothing
 * this page holds reaches the next user.
 */
export function useSignOut() {
  const authStore = useAuthStore()

  function leave(): void {
    window.location.assign('/login')
  }

  /** This device only; signs out here even when the server cannot be reached. */
  async function signOut(): Promise<void> {
    await authStore.logout()
    leave()
  }

  /** Every device, this one included; throws, still signed in, when the server refuses. */
  async function signOutEverywhere(): Promise<void> {
    await authStore.logoutEverywhere()
    leave()
  }

  return { signOut, signOutEverywhere }
}
