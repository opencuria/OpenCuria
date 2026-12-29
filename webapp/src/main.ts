import { createApp } from 'vue'
import { createPinia } from 'pinia'

import App from './App.vue'
import { preloadOpenedPage, router } from './router'

import '@/assets/main.css'

import { useAuthStore } from '@/stores/auth'
import { useWorkspaceStore } from '@/stores/workspaces'
import { connect as connectSocket, fenceWorkspaceTransitions } from '@/services/socket'
import { loadConfig } from '@/services/config'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
// Terminal and file traffic waits while a workspace starts, stops or is replaced.
fenceWorkspaceTransitions((workspaceId) =>
  useWorkspaceStore(pinia).isWorkspaceTransitioning(workspaceId),
)

/** Load runtime config first (fetches /config.json in production), then auth, then mount. */
async function start(): Promise<void> {
  await loadConfig()
  // Installing the router starts auth guards, which need the configured API URL.
  app.use(router)
  const authStore = useAuthStore(pinia)
  const sessionChecked = authStore.initialize()
  if (authStore.isAuthenticated) preloadOpenedPage()
  await sessionChecked
  app.mount('#app')
  // Connect Socket.IO only when authenticated
  if (authStore.isAuthenticated) connectSocket()
}

void start()
