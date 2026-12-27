import { createRouter, createWebHistory, type RouteLocationNormalized } from 'vue-router'
import { notifyOpenFailure } from '@/components/common/lazyComponent'
import { useAuthStore } from '@/stores/auth'

export const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    // ---- Public routes (no auth required) ----
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { guest: true },
    },
    {
      path: '/sso/callback',
      name: 'sso-callback',
      component: () => import('@/views/SsoCallbackView.vue'),
      meta: { guest: true },
    },
    {
      path: '/forgot-password',
      name: 'forgot-password',
      component: () => import('@/views/ForgotPasswordView.vue'),
      meta: { guest: true },
    },
    {
      // A reset link from an email or an admin.
      path: '/reset-password/:token',
      name: 'reset-password',
      component: () => import('@/views/ResetPasswordView.vue'),
      meta: { guest: true },
    },
    {
      // An invitation link: signed-in and signed-out visitors alike.
      path: '/invite/:token',
      name: 'invitation',
      component: () => import('@/views/InvitationView.vue'),
    },
    {
      // A web preview opened without its login gets a fresh ticket here.
      path: '/preview/:key',
      name: 'preview-entry',
      component: () => import('@/views/PreviewEntryView.vue'),
      meta: { requiresAuth: true, requiresOrg: true, returnAfterLogin: true },
    },
    {
      // An app (Claude, Claude Code, ...) asks the user to connect it.
      path: '/oauth/authorize',
      name: 'oauth-authorize',
      component: () => import('@/views/OAuthConsentView.vue'),
      meta: { requiresAuth: true, returnAfterLogin: true },
    },
    {
      path: '/create-organization',
      name: 'create-organization',
      component: () => import('@/views/CreateOrganizationView.vue'),
      meta: { requiresAuth: true },
    },

    // ---- Authenticated routes (inside AppLayout) ----
    {
      path: '/',
      component: () => import('@/components/layout/AppLayout.vue'),
      meta: { requiresAuth: true, requiresOrg: true },
      children: [
        {
          path: '',
          name: 'home',
          component: () => import('@/views/ChatHomeView.vue'),
          meta: { title: 'New Chat', fullBleed: true },
        },
        {
          path: 'workspaces',
          name: 'workspaces',
          component: () => import('@/views/WorkspacesView.vue'),
          meta: { title: 'Workspaces' },
        },
        {
          path: 'scheduled-tasks',
          name: 'scheduled-tasks',
          component: () => import('@/views/ScheduledTasksView.vue'),
          meta: { title: 'Scheduled tasks', fullBleed: true },
        },
        {
          path: 'workspaces/:id',
          name: 'workspace-detail',
          component: () => import('@/views/WorkspaceDetailView.vue'),
          meta: { title: 'Workspace', hideTopBar: true, fullBleed: true },
        },
      ],
    },
  ],
})

/**
 * Load the code of the opened page while the session check still runs, so the
 * page renders as soon as the check lets the user in.
 */
export function preloadOpenedPage(): void {
  for (const record of router.resolve(router.options.history.location).matched) {
    const page = record.components?.['default']
    // The navigation loads it again and tells the user when that fails.
    if (typeof page === 'function') {
      Promise.resolve((page as () => unknown)()).catch(() => undefined)
    }
  }
}

/** The sign-in state the navigation guard decides on. */
type AuthView = Pick<
  ReturnType<typeof useAuthStore>,
  'isAuthenticated' | 'hasOrganizations' | 'activeOrganizationId'
>

/** Where a signed-in user goes instead of `to`, or undefined to let them pass. */
function signedInRedirect(to: RouteLocationNormalized, auth: AuthView): string | undefined {
  // Users with existing organizations should never see create-organization page
  if (to.name === 'create-organization' && auth.hasOrganizations) return '/'
  // Guest-only pages send signed-in users home
  if (to.meta.guest === true) return auth.hasOrganizations ? '/' : '/create-organization'
  // If route requires an active org and user has none → create one.
  // Skip this redirect if we have a stored activeOrganizationId —
  // that means the user had an org before but fetchMe() may have failed to
  // reload the list (e.g. transient network error on page reload).
  const requiresOrg = to.matched.some((r) => r.meta.requiresOrg)
  if (requiresOrg && !auth.hasOrganizations && !auth.activeOrganizationId) {
    return '/create-organization'
  }
  return undefined
}

router.beforeEach(async (to) => {
  const authStore = useAuthStore()

  if (!authStore.initialized) {
    await authStore.initialize()
  }

  if (authStore.isAuthenticated) return signedInRedirect(to, authStore)
  // If route requires auth and user is not authenticated → login
  if (!to.matched.some((r) => r.meta.requiresAuth)) return undefined
  // The way back of a preview or an app's consent survives the login (LoginView goes on to it).
  return to.meta.returnAfterLogin === true
    ? { path: '/login', query: { next: to.fullPath } }
    : '/login'
})

/** Navigation errors the user was told about. */
const reportedErrors = new WeakSet<Error>()

/**
 * Tell the user when a navigation fails instead of leaving them where they
 * were without a word. A page whose code did not load (the network changed,
 * or a deploy replaced the file) offers to load the target page anew; while no
 * page is there at all, the notice is all there is and stays.
 */
router.onError((error: unknown, to: RouteLocationNormalized) => {
  if (error instanceof Error) reportedErrors.add(error)
  const empty = router.currentRoute.value.matched.length === 0
  const duration = empty ? Infinity : undefined
  notifyOpenFailure('Could not open the page', error, router.resolve(to).href, duration)
})

/**
 * `router.push()` still rejects with the error the user was told about, and
 * most callers start a navigation without waiting for it. That rejection is
 * handled by the notice; do not report it again as an uncaught error.
 */
window.addEventListener('unhandledrejection', (event: PromiseRejectionEvent) => {
  const reason: unknown = event.reason
  if (reason instanceof Error && reportedErrors.has(reason)) event.preventDefault()
})
