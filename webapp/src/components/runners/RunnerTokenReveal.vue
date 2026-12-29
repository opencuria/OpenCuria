<!--
  RunnerTokenReveal — a runner token shown once, with the install command that
  connects a KVM host to this control plane with it.
-->
<script setup lang="ts">
import { computed } from 'vue'
import type { RunnerCreateResult } from '@opencuria/client/types/runners'
import { INSTALL_SCRIPT_URL } from '@opencuria/chat-core/installer'
import { getConfig } from '@/services/config'
import CopyButton from '@/components/common/CopyButton.vue'

const props = defineProps<{ result: RunnerCreateResult; commandLabel: string }>()

/**
 * One-line runner setup for a KVM host, pointing at this control plane and
 * pinned to its version (latest is the installer's default). A plain HTTP
 * control plane was accepted at installation; its runners need the same flag.
 */
const installCommand = computed(() => {
  const backendUrl = getConfig().wsBaseUrl || window.location.origin
  const version = props.result.control_plane_version
  const pinned = version && version !== 'latest' ? ` --version ${version}` : ''
  const insecure = /^(http|ws):\/\//.test(backendUrl) ? ' --insecure-http' : ''
  return (
    `curl -fsSL ${INSTALL_SCRIPT_URL} | sudo bash -s -- runner ` +
    `--url ${backendUrl} --token ${props.result.api_token}${pinned}${insecure}`
  )
})
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="rounded-md border border-warning/40 bg-warning-muted p-4">
      <p class="mb-2 text-sm font-medium text-foreground">Save this API token now</p>
      <p class="mb-3 text-xs text-muted-foreground">
        This token will not be shown again. Store it securely.
      </p>
      <div class="flex items-center gap-2">
        <code
          class="flex-1 break-all rounded-md border border-border bg-card px-3 py-2 font-mono text-xs select-all"
        >
          {{ result.api_token }}
        </code>
        <CopyButton :text="result.api_token" label="runner token" variant="outline" />
      </div>
    </div>

    <div>
      <p class="mb-2 text-sm font-medium text-foreground">{{ commandLabel }}</p>
      <div class="flex items-center gap-2">
        <code
          class="flex-1 break-all rounded-md border border-border bg-card px-3 py-2 font-mono text-xs select-all"
        >
          {{ installCommand }}
        </code>
        <CopyButton :text="installCommand" label="install command" variant="outline" />
      </div>
    </div>
  </div>
</template>
