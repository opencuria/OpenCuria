import { createRouter, createWebHistory, type RouteLocationNormalized } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = createRouter({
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
  return to.matched.some((r) => r.meta.requiresAuth) ? '/login' : undefined
})

export default router
