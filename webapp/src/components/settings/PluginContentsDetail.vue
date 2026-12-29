<script setup lang="ts">
/**
 * What a plugin contains: its skills (with the files of their folders),
 * MCP servers, credentials, settings and the setup it runs in workspaces.
 */
import { computed, ref } from 'vue'
import {
  BookText,
  ChevronRight,
  FileCode2,
  Globe,
  KeyRound,
  Lock,
  PackageCheck,
  SlidersHorizontal,
  Terminal,
} from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import CopyButton from '@/components/common/CopyButton.vue'
import SettingsSection from './SettingsSection.vue'
import {
  credentialSourceLabel,
  mcpEndpoint,
  mcpTransportLabel,
  serverVariableList,
  skillFilesLabel,
  type Plugin,
} from '@opencuria/chat-core/plugins'
import { formatAttachmentSize } from '@opencuria/chat-core/harnessAttachments'

const props = defineProps<{ plugin: Plugin }>()
const emit = defineEmits<{ 'add-credential': [serviceId: string] }>()

const skills = computed(() => [...props.plugin.skills].sort((a, b) => a.position - b.position))
/** Only plugins the caller manages show their scripts; others say what they do. */
const scripts = computed(() =>
  [
    { os: 'Linux', script: props.plugin.setup_script_linux },
    { os: 'Windows', script: props.plugin.setup_script_windows },
  ].filter((entry) => entry.script.trim()),
)
const expandedSkills = ref<string[]>([])

function setSkillOpen(id: string, value: boolean): void {
  expandedSkills.value = value
    ? [...expandedSkills.value, id]
    : expandedSkills.value.filter((entry) => entry !== id)
}
</script>

<template>
  <p
    v-if="!plugin.skills.length && !plugin.mcp_servers.length"
    class="rounded-lg border border-dashed border-border px-4 py-3 text-sm text-muted-foreground"
  >
    This plugin is empty.{{ plugin.editable ? ' Edit it to add skills or MCP servers.' : '' }}
  </p>

  <SettingsSection v-if="plugin.skills.length" title="Skills" aria-label="Skills">
    <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
      <Collapsible
        v-for="skill in skills"
        :key="skill.id"
        :open="expandedSkills.includes(skill.id)"
        @update:open="setSkillOpen(skill.id, $event)"
      >
        <CollapsibleTrigger
          class="flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        >
          <BookText :size="16" class="mt-0.5 shrink-0 text-muted-foreground" />
          <span class="min-w-0 flex-1">
            <span class="block text-sm font-medium">{{ skill.name }}</span>
            <span
              v-if="skill.description"
              class="mt-0.5 block text-sm text-muted-foreground"
              :class="expandedSkills.includes(skill.id) ? undefined : 'line-clamp-1'"
              >{{ skill.description }}</span
            >
            <span
              v-if="skill.files.length || skill.license"
              class="mt-0.5 block text-xs text-muted-foreground"
              :data-testid="`plugin-skill-meta-${skill.slug}`"
              >{{
                [skillFilesLabel(skill.files), skill.license ? `License: ${skill.license}` : '']
                  .filter(Boolean)
                  .join(' · ')
              }}</span
            >
          </span>
          <ChevronRight
            :size="15"
            class="mt-0.5 shrink-0 text-muted-foreground transition-transform"
            :class="expandedSkills.includes(skill.id) ? 'rotate-90' : undefined"
          />
        </CollapsibleTrigger>
        <CollapsibleContent>
          <pre
            class="mx-4 mb-3 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/50 px-3 py-2.5 font-mono text-xs leading-relaxed text-foreground/90"
            >{{ skill.body }}</pre
          >
          <ul
            v-if="skill.files.length"
            class="mx-4 mb-3 max-h-48 divide-y divide-border overflow-y-auto rounded-md border border-border"
          >
            <li
              v-for="file in skill.files"
              :key="file.path"
              class="flex items-center gap-2 px-3 py-1.5 text-xs"
            >
              <FileCode2 :size="13" class="shrink-0 text-muted-foreground" />
              <span class="min-w-0 flex-1 truncate font-mono">{{ file.path }}</span>
              <span class="shrink-0 tabular-nums text-muted-foreground">{{
                formatAttachmentSize(file.size)
              }}</span>
            </li>
          </ul>
          <p
            v-if="skill.source_url || skill.compatibility"
            class="mx-4 mb-4 text-xs text-muted-foreground"
          >
            <template v-if="skill.compatibility">{{ skill.compatibility }}</template
            ><template v-if="skill.source_url && skill.compatibility"> · </template>
            <a
              v-if="skill.source_url"
              :href="skill.source_url"
              target="_blank"
              rel="noopener noreferrer"
              class="underline"
              >Source</a
            >
          </p>
        </CollapsibleContent>
      </Collapsible>
    </div>
  </SettingsSection>

  <SettingsSection v-if="plugin.mcp_servers.length" title="MCP servers" aria-label="MCP servers">
    <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
      <div v-for="server in plugin.mcp_servers" :key="server.id" class="px-4 py-3">
        <div class="flex items-center gap-3">
          <component
            :is="server.transport === 'stdio' ? Terminal : Globe"
            :size="16"
            class="shrink-0 text-muted-foreground"
          />
          <span class="min-w-0 flex-1 truncate text-sm font-medium">{{ server.name }}</span>
          <Badge v-if="server.auth_type === 'oauth'" variant="secondary">OAuth</Badge>
          <Badge variant="outline">{{ mcpTransportLabel(server.transport) }}</Badge>
        </div>
        <div
          v-if="mcpEndpoint(server)"
          class="mt-2 flex items-center gap-1 rounded-md bg-muted/50 pl-3 pr-1 ml-7"
        >
          <code class="min-w-0 flex-1 truncate py-1.5 font-mono text-xs">{{
            mcpEndpoint(server)
          }}</code>
          <CopyButton :text="mcpEndpoint(server)" label="Copy" />
        </div>
        <div v-if="serverVariableList(server).length" class="mt-2 ml-7 flex flex-wrap gap-1.5">
          <Badge
            v-for="variable in serverVariableList(server)"
            :key="variable.name"
            variant="outline"
            class="font-mono"
            :title="variable.secret ? `${variable.name} comes from a credential` : undefined"
            ><Lock v-if="variable.secret" />{{ variable.name }}</Badge
          >
        </div>
      </div>
    </div>
  </SettingsSection>

  <SettingsSection v-if="plugin.settings.length" title="Settings" aria-label="Settings">
    <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
      <div
        v-for="setting in plugin.settings"
        :key="setting.key"
        class="flex items-start gap-3 px-4 py-3"
        :data-testid="`plugin-setting-${setting.key}`"
      >
        <SlidersHorizontal :size="16" class="mt-0.5 shrink-0 text-muted-foreground" />
        <div class="min-w-0 flex-1">
          <p class="text-sm font-medium">
            {{ setting.label || setting.key }}
            <span v-if="!setting.required" class="text-xs font-normal text-muted-foreground"
              >· optional</span
            >
          </p>
          <p class="text-xs text-muted-foreground">
            {{ setting.description || `Each workspace sets it when enabling the plugin.`
            }}<template v-if="setting.default"> · Default: {{ setting.default }}</template>
          </p>
        </div>
      </div>
    </div>
  </SettingsSection>

  <SettingsSection v-if="plugin.has_setup" title="Setup" aria-label="Setup">
    <div
      class="rounded-lg border border-border bg-card px-4 py-3"
      data-testid="plugin-setup-detail"
    >
      <p class="flex items-center gap-2 text-sm">
        <PackageCheck :size="16" class="shrink-0 text-muted-foreground" />
        Installs software into each workspace that enables it, once per version.
      </p>
      <div v-for="entry in scripts" :key="entry.os" class="mt-3">
        <p class="mb-1 text-xs font-medium text-muted-foreground">{{ entry.os }}</p>
        <pre
          class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/50 px-3 py-2.5 font-mono text-xs leading-relaxed text-foreground/90"
          >{{ entry.script }}</pre
        >
      </div>
    </div>
  </SettingsSection>

  <SettingsSection
    v-if="plugin.credential_requirements.length"
    title="Credentials"
    aria-label="Credentials"
  >
    <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
      <div
        v-for="requirement in plugin.credential_requirements"
        :key="requirement.id"
        class="flex flex-wrap items-center gap-3 px-4 py-3"
      >
        <KeyRound :size="16" class="shrink-0 text-muted-foreground" />
        <div class="min-w-0 flex-1">
          <p class="text-sm font-medium">
            {{ requirement.service_name }}
            <span v-if="!requirement.required" class="text-xs font-normal text-muted-foreground"
              >· optional</span
            >
          </p>
          <p
            class="text-xs text-muted-foreground"
            :data-testid="`plugin-credential-source-${requirement.key}`"
          >
            {{ credentialSourceLabel(requirement)
            }}<template v-if="requirement.description"> · {{ requirement.description }}</template>
          </p>
        </div>
        <Button
          v-if="!requirement.credential_id"
          size="sm"
          variant="outline"
          :data-testid="`plugin-add-credential-${requirement.service_id}`"
          @click="emit('add-credential', requirement.service_id)"
          >Add credential</Button
        >
      </div>
    </div>
  </SettingsSection>
</template>
