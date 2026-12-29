<!--
  PluginSetupEditor — what a plugin installs into a workspace: an idempotent
  script per guest OS that runs once per workspace and plugin version (when
  the plugin is enabled, after a new version, a reset or an image update).
  Exit code 0 means ready; the agent gets the plugin only then.
-->
<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import type { PluginSetupForm } from '@opencuria/chat-core/pluginForms'

defineProps<{ disabled?: boolean }>()
const setup = defineModel<PluginSetupForm>({ required: true })
const open = defineModel<boolean>('open', { default: false })

function update(patch: Partial<PluginSetupForm>): void {
  setup.value = { ...setup.value, ...patch }
}

function setMinutes(value: string | number): void {
  const minutes = Math.round(Number(value))
  if (Number.isFinite(minutes) && minutes > 0) update({ timeoutSeconds: minutes * 60 })
}
</script>

<template>
  <Collapsible v-model:open="open">
    <CollapsibleTrigger
      class="flex w-full items-center gap-2 text-left text-sm font-semibold focus-visible:outline-none"
      data-testid="plugin-setup"
    >
      <ChevronRight
        :size="15"
        class="text-muted-foreground transition-transform"
        :class="open ? 'rotate-90' : undefined"
      />
      Setup
      <span class="text-xs font-normal text-muted-foreground">Software it installs</span>
    </CollapsibleTrigger>
    <CollapsibleContent class="mt-3">
      <div class="space-y-4" data-testid="plugin-setup-editor">
        <p class="text-xs text-muted-foreground">
          Installs the software the plugin needs. It runs once per workspace and version, must be
          safe to run again and finish quickly when nothing is missing. Settings arrive as
          <code>OPENCURIA_SETTING_&lt;KEY&gt;</code>.
        </p>
        <div class="space-y-2">
          <Label for="plugin-setup-linux">Linux (bash)</Label>
          <Textarea
            id="plugin-setup-linux"
            :model-value="setup.linux"
            :rows="6"
            class="font-mono text-xs leading-relaxed"
            placeholder="command -v pandoc >/dev/null || sudo apt-get install -y pandoc"
            :disabled="disabled"
            data-testid="plugin-setup-linux"
            @update:model-value="update({ linux: String($event) })"
          />
        </div>
        <div class="space-y-2">
          <Label for="plugin-setup-windows">Windows (PowerShell)</Label>
          <Textarea
            id="plugin-setup-windows"
            :model-value="setup.windows"
            :rows="3"
            class="font-mono text-xs leading-relaxed"
            :disabled="disabled"
            data-testid="plugin-setup-windows"
            @update:model-value="update({ windows: String($event) })"
          />
        </div>
        <div class="flex items-center gap-3">
          <Label for="plugin-setup-timeout" class="shrink-0">Time limit (minutes)</Label>
          <Input
            id="plugin-setup-timeout"
            type="number"
            min="1"
            max="60"
            class="w-24"
            :model-value="String(Math.round(setup.timeoutSeconds / 60))"
            :disabled="disabled"
            data-testid="plugin-setup-timeout"
            @update:model-value="setMinutes"
          />
        </div>
      </div>
    </CollapsibleContent>
  </Collapsible>
</template>
