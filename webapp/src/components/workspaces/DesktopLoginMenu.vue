<script setup lang="ts">
/**
 * DesktopLoginMenu — the desktop toolbar's "Logins": the test and website
 * logins that fit the active tab of the connected desktop's shared browser.
 * Filling runs on the server while this viewer holds the desktop input, so
 * agents wait and see nothing of it; website-login secrets never reach the
 * browser.
 */
import { errorMessage } from '@opencuria/client/failures'
import { computed, ref } from 'vue'
import type { DesktopWebsiteLogin, TestLogin, TestLoginFile } from '@opencuria/client/logins'
import { desktopFillNotice } from '@opencuria/chat-core/testLogins'
import { desktopLogins, fillDesktopLogin } from '@/services/logins.api'
import { useDesktopStore } from '@/stores/desktop'
import { desktopViewerClientId } from '@/stores/desktopViewer'
import { useNotificationStore } from '@/stores/notifications'
import LoginMenu from './LoginMenu.vue'

const desktopStore = useDesktopStore()
const notifications = useNotificationStore()
/** The workspace whose desktop this viewer shows; null while none is connected. */
const workspaceId = computed(() => (desktopStore.isConnected ? desktopStore.workspaceId : null))
const origin = ref<string | null>(null)
const testLogins = ref<TestLoginFile[]>([])
const websiteLogins = ref<DesktopWebsiteLogin[]>([])
const loading = ref(false)
const error = ref('')
const busy = ref(false)

async function load(): Promise<void> {
  const workspace = workspaceId.value
  if (!workspace) return
  loading.value = true
  error.value = ''
  try {
    const offer = await desktopLogins(workspace)
    origin.value = offer.origin
    testLogins.value = offer.test_logins
    websiteLogins.value = offer.website_logins
  } catch (e: unknown) {
    error.value = errorMessage(e, 'Could not load the logins.')
  } finally {
    loading.value = false
  }
}

async function fill(login: { test_login: string } | { credential_id: string }): Promise<void> {
  const workspace = workspaceId.value
  if (busy.value || origin.value === null || !workspace) return
  busy.value = true
  try {
    const result = await fillDesktopLogin(workspace, {
      viewer_client_id: desktopViewerClientId,
      origin: origin.value,
      ...login,
    })
    const notice = desktopFillNotice(result.status)
    if (notice.ok) notifications.success(notice.title, notice.detail)
    else notifications.info(notice.title, notice.detail)
  } catch (e: unknown) {
    notifications.error('Could not fill the login', errorMessage(e, 'Try again.'))
  } finally {
    busy.value = false
  }
}

function fillTest(login: TestLogin): void {
  void fill({ test_login: login.name })
}

function fillWebsite(login: DesktopWebsiteLogin): void {
  void fill({ credential_id: login.id })
}
</script>

<template>
  <LoginMenu
    :origin="origin"
    :test-logins="testLogins"
    :website-logins="websiteLogins"
    :loading="loading"
    :error="error"
    :busy="busy"
    :disabled="!workspaceId"
    @open="load"
    @fill-test="fillTest"
    @fill-website="fillWebsite"
  />
</template>
