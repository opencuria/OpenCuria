<!--
  PluginEditorDialog — create or edit a personal or organization plugin:
  name, description and category, skills (folders with their files), MCP
  servers, settings, setup and (advanced) further credentials. Every
  credential belongs to the plugin the same way: a credential service,
  optionally with the credential the plugin always uses. MCP servers can be
  pasted as JSON (Claude, Cursor, VS Code), a URL or a command line, or come
  from the MCP Registry; skills from GitHub, skills.sh or a ZIP; a whole
  Claude Code plugin from GitHub (not reviewed: the user checks them before
  saving).
-->
<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { withEntryOpen } from '@/lib/expandedEntries'
import { ChevronRight, ClipboardPaste, KeyRound, Library, PackageOpen, Plus } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import PluginAboutFields from './PluginAboutFields.vue'
import PluginMcpImport from './PluginMcpImport.vue'
import PluginRegistryImport from './PluginRegistryImport.vue'
import PluginSectionHeader from './PluginSectionHeader.vue'
import PluginMcpServerEditor from './PluginMcpServerEditor.vue'
import PluginRequirementEditor from './PluginRequirementEditor.vue'
import type { CredentialOption } from './PluginVariableRow.vue'
import PluginSettingsSection from './PluginSettingsSection.vue'
import PluginSetupEditor from './PluginSetupEditor.vue'
import PluginSkillsSection from './PluginSkillsSection.vue'
import PluginSourceImport from './PluginSourceImport.vue'
import { useAuthStore } from '@/stores/auth'
import { useCredentialStore } from '@/stores/credentials'
import { usePluginStore } from '@/stores/plugins'
import type { Plugin, PluginImport, RegistryImport } from '@opencuria/chat-core/plugins'
import {
  PLACEHOLDER_EXAMPLE,
  emptyMcpForm,
  emptyPluginForm,
  emptyRequirementForm,
  emptySetupForm,
  setRequirementService,
  updateEntry,
  keepUsableCredentials,
  type PluginFormModel,
} from '@opencuria/chat-core/pluginForms'
import {
  applyPluginImport,
  applyRegistryImport,
  parseMcpConfig,
} from '@opencuria/chat-core/pluginFormImports'
import {
  formToCreateIn,
  formToUpdateIn,
  pluginToForm,
} from '@opencuria/chat-core/pluginFormPayloads'
import {
  entryErrors,
  generalErrors,
  mcpLabel,
  requirementLabel,
  settingLabel,
  skillLabel,
  validatePluginForm,
} from '@opencuria/chat-core/pluginFormValidation'

const props = defineProps<{ plugin: Plugin | null }>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ saved: [plugin: Plugin] }>()

const pluginStore = usePluginStore()
const credentialStore = useCredentialStore()
const authStore = useAuthStore()

const form: PluginFormModel = reactive(emptyPluginForm())
const submitting = ref(false)
const attempted = ref(false)
const serverError = ref<string | null>(null)
const expanded = ref<string[]>([])
const importOpen = ref(false)
const importText = ref('')
const importError = ref<string | null>(null)
const registryOpen = ref(false)
const oauthUnavailable = ref(false)
const advancedOpen = ref(false)
const setupOpen = ref(false)
const pluginImportOpen = ref(false)
const importNotices = ref<string[]>([])

const isEdit = computed(() => props.plugin !== null)
const canShare = computed(() => !isEdit.value && authStore.isAdmin)
const services = computed(() =>
  credentialStore.services.filter(
    (service) =>
      service.organization_id === null ||
      service.organization_id === authStore.activeOrganizationId,
  ),
)
/** Credentials the plugin may use: organization plugins share organization ones only. */
const usableCredentials = computed<CredentialOption[]>(() =>
  credentialStore.credentials
    .filter((credential) => form.scope === 'personal' || credential.scope === 'organization')
    .map(({ id, name, service_id, service_name, credential_type }) => ({
      id,
      name,
      service_id,
      service_name,
      credential_type,
    })),
)
const valueCredentials = computed(() =>
  usableCredentials.value.filter((credential) => credential.credential_type === 'env'),
)
function credentialsOf(serviceId: string): CredentialOption[] {
  return serviceId ? usableCredentials.value.filter((entry) => entry.service_id === serviceId) : []
}
const errors = computed(() =>
  validatePluginForm({
    ...form,
    availableServices: credentialStore.servicesLoaded ? credentialStore.services : undefined,
  }),
)
const shownErrors = computed(() => (attempted.value ? errors.value : []))
const general = computed(() => generalErrors(shownErrors.value))

function reset(): void {
  const next = props.plugin ? pluginToForm(props.plugin) : emptyPluginForm()
  Object.assign(form, next)
  submitting.value = false
  attempted.value = false
  serverError.value = null
  importOpen.value = false
  importText.value = ''
  importError.value = null
  registryOpen.value = false
  oauthUnavailable.value = false
  advancedOpen.value = next.requirements.length > 0
  const scripts = next.setup
  setupOpen.value =
    scripts !== undefined && (scripts.linux.trim() !== '' || scripts.windows.trim() !== '')
  pluginImportOpen.value = false
  importNotices.value = []
  // New plugins start with nothing expanded; existing ones show their content collapsed.
  expanded.value = []
}

watch(
  () => [open.value, props.plugin?.id] as const,
  ([isOpen]) => {
    if (!isOpen) return
    reset()
    if (!authStore.activeOrganizationId) return
    if (!credentialStore.servicesLoaded) void credentialStore.fetchServices()
    void credentialStore.fetchCredentials()
  },
  { immediate: true },
)
/** Organization plugins share organization credentials only. */
function setScope(value: unknown): void {
  form.scope = value === 'organization' ? 'organization' : 'personal'
  const usable = new Set(usableCredentials.value.map((credential) => credential.id))
  Object.assign(
    form,
    keepUsableCredentials(form, (id) => usable.has(id)),
  )
}

function isExpanded(uid: string): boolean {
  return expanded.value.includes(uid)
}
function setExpanded(uid: string, value: boolean): void {
  expanded.value = withEntryOpen(expanded.value, uid, value)
}

function addServer(): void {
  const server = emptyMcpForm()
  form.mcps.push(server)
  setExpanded(server.uid, true)
}
function importServers(): void {
  const result = parseMcpConfig(importText.value)
  if (result.error) {
    importError.value = result.error
    return
  }
  form.mcps.push(...result.servers)
  result.servers.forEach((server) => {
    setExpanded(server.uid, true)
  })
  importOpen.value = false
  importText.value = ''
  importError.value = null
}
function importRegistryEntry(entry: RegistryImport): void {
  const result = applyRegistryImport(form, entry, services.value)
  Object.assign(form, result.form)
  result.servers.forEach((server) => {
    setExpanded(server.uid, true)
  })
  oauthUnavailable.value = result.oauthUnavailable
  if (result.form.requirements.length) advancedOpen.value = true
  registryOpen.value = false
}
function importClaudePlugin(result: PluginImport): void {
  Object.assign(form, applyPluginImport(form, result))
  importNotices.value = result.notices
  if (form.setup?.linux.trim()) setupOpen.value = true
  pluginImportOpen.value = false
}
const pluginSettings = computed({
  get: () => form.settings ?? [],
  set: (value) => {
    form.settings = value
  },
})
function addRequirement(): void {
  form.requirements.push(emptyRequirementForm())
  advancedOpen.value = true
}
function setRequirement(uid: string, serviceId: string): void {
  const service = services.value.find((entry) => entry.id === serviceId)
  Object.assign(
    form,
    service
      ? setRequirementService(form, uid, service)
      : updateEntry(form, 'requirements', uid, (req) => ({ ...req, serviceId })),
  )
}
function setRequirementCredential(uid: string, credentialId: string): void {
  Object.assign(
    form,
    updateEntry(form, 'requirements', uid, (req) => ({ ...req, credentialId })),
  )
}

function setOpen(value: boolean): void {
  if (!submitting.value) open.value = value
}

/** Expand the entries that need attention. */
function revealErrors(): void {
  for (const [index, skill] of form.skills.entries())
    if (entryErrors(errors.value, skillLabel(index)).length) setExpanded(skill.uid, true)
  for (const [index, server] of form.mcps.entries())
    if (entryErrors(errors.value, mcpLabel(server, index)).length) setExpanded(server.uid, true)
  for (const [index, setting] of (form.settings ?? []).entries())
    if (entryErrors(errors.value, settingLabel(index)).length) setExpanded(setting.uid, true)
  if (
    form.requirements.some((req, i) => entryErrors(errors.value, requirementLabel(req, i)).length)
  )
    advancedOpen.value = true
}

async function save(): Promise<void> {
  if (submitting.value) return
  attempted.value = true
  if (errors.value.length) {
    revealErrors()
    return
  }
  submitting.value = true
  serverError.value = null
  try {
    const saved = props.plugin
      ? await pluginStore.updatePlugin(props.plugin.id, formToUpdateIn(form))
      : await pluginStore.createPlugin(formToCreateIn(form))
    if (saved) {
      emit('saved', saved)
      open.value = false
    } else serverError.value = pluginStore.lastError ?? 'The plugin could not be saved.'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <Dialog :open="open" @update:open="setOpen">
    <DialogContent
      class="max-w-[46rem]! sm:max-w-[46rem]! w-[calc(100vw-2rem)]!"
      data-testid="plugin-editor-dialog"
    >
      <DialogHeader>
        <DialogTitle>{{ isEdit ? 'Edit plugin' : 'New plugin' }}</DialogTitle>
        <DialogDescription>
          Give your agents skills and tools. Enable the plugin per workspace.
        </DialogDescription>
      </DialogHeader>

      <DialogBody class="max-h-[70dvh] overflow-y-auto">
        <form id="plugin-editor-form" class="flex flex-col gap-7" @submit.prevent="save">
          <div
            v-if="serverError"
            role="alert"
            class="rounded-md border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive"
            data-testid="plugin-editor-error"
          >
            {{ serverError }}
          </div>

          <div class="-mt-3 flex flex-col gap-2">
            <Button
              v-if="!pluginImportOpen"
              size="sm"
              variant="ghost"
              type="button"
              class="self-start"
              data-testid="plugin-import-claude"
              :disabled="submitting"
              @click="pluginImportOpen = true"
              ><PackageOpen /> Import a Claude Code plugin</Button
            >
            <PluginSourceImport
              v-else
              kind="plugin"
              @plugin="importClaudePlugin"
              @cancel="pluginImportOpen = false"
            />
            <ul
              v-if="importNotices.length"
              class="list-disc space-y-0.5 rounded-md border border-amber-500/30 bg-amber-500/10 py-2 pl-7 pr-3 text-xs text-amber-700 dark:text-amber-400"
              data-testid="plugin-import-notices"
            >
              <li v-for="notice in importNotices" :key="notice">{{ notice }}</li>
            </ul>
          </div>

          <PluginAboutFields
            v-model:name="form.name"
            v-model:description="form.description"
            :category="form.category ?? ''"
            :scope="form.scope"
            :can-share="canShare"
            :disabled="submitting"
            @scope="setScope"
            @update:category="form.category = $event"
          />

          <PluginSkillsSection
            v-model="form.skills"
            v-model:expanded="expanded"
            :errors="shownErrors"
            :disabled="submitting"
            @notices="importNotices = $event"
          />

          <section class="space-y-3" aria-label="MCP servers">
            <PluginSectionHeader title="MCP servers" description="Tools agents can call.">
              <Button
                size="sm"
                variant="ghost"
                type="button"
                data-testid="plugin-import-registry"
                :disabled="submitting"
                @click="((registryOpen = !registryOpen), (importOpen = false))"
                ><Library /> Registry</Button
              >
              <Button
                size="sm"
                variant="ghost"
                type="button"
                data-testid="plugin-import-mcp"
                :disabled="submitting"
                @click="((importOpen = !importOpen), (registryOpen = false))"
                ><ClipboardPaste /> Paste</Button
              >
              <Button
                size="sm"
                variant="outline"
                type="button"
                data-testid="plugin-add-mcp"
                :disabled="submitting"
                @click="addServer"
                ><Plus /> Server</Button
              >
            </PluginSectionHeader>
            <PluginRegistryImport
              v-if="registryOpen"
              @imported="importRegistryEntry"
              @cancel="registryOpen = false"
            />
            <p
              v-if="form.source"
              class="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400"
              data-testid="plugin-registry-notice"
            >
              From the MCP Registry ({{ form.source.registryName }}
              {{ form.source.registryVersion }}), not reviewed by OpenCuria. Check the servers
              before you save.
              <template v-if="oauthUnavailable">
                It signs in with OAuth: an admin first adds an MCP OAuth credential service for its
                URL.</template
              >
            </p>
            <PluginMcpImport
              v-if="importOpen"
              v-model="importText"
              :error="importError"
              @apply="importServers"
              @cancel="importOpen = false"
            />
            <PluginMcpServerEditor
              v-for="(server, index) in form.mcps"
              :key="server.uid"
              :model-value="server"
              :open="isExpanded(server.uid)"
              :index="index"
              :errors="entryErrors(shownErrors, mcpLabel(server, index))"
              :requirements="form.requirements"
              :services="services"
              :credentials="valueCredentials"
              :disabled="submitting"
              @update:model-value="(value) => (form.mcps[index] = value)"
              @update:open="setExpanded(server.uid, $event)"
              @remove="form.mcps.splice(index, 1)"
            />
          </section>

          <PluginSettingsSection
            v-model="pluginSettings"
            v-model:expanded="expanded"
            :errors="shownErrors"
            :disabled="submitting"
          />

          <PluginSetupEditor
            v-model:open="setupOpen"
            :model-value="form.setup ?? emptySetupForm()"
            :disabled="submitting"
            @update:model-value="(value) => (form.setup = value)"
          />

          <Collapsible v-model:open="advancedOpen">
            <CollapsibleTrigger
              class="flex w-full items-center gap-2 text-left text-sm font-semibold focus-visible:outline-none"
              data-testid="plugin-advanced"
            >
              <ChevronRight
                :size="15"
                class="text-muted-foreground transition-transform"
                :class="advancedOpen ? 'rotate-90' : undefined"
              />
              More credentials
              <span class="text-xs font-normal text-muted-foreground">Advanced</span>
            </CollapsibleTrigger>
            <CollapsibleContent class="mt-3 space-y-3">
              <p class="text-xs text-muted-foreground">
                Credentials the plugin needs besides its secret variables, such as an OAuth sign-in.
                Choose one the plugin always uses, or let each workspace add its own. Use it in a
                value as <code>{{ PLACEHOLDER_EXAMPLE }}</code
                >.
              </p>
              <PluginRequirementEditor
                v-for="(req, index) in form.requirements"
                :key="req.uid"
                :model-value="req"
                :index="index"
                :services="services"
                :credentials="credentialsOf(req.serviceId)"
                :errors="entryErrors(shownErrors, requirementLabel(req, index))"
                :disabled="submitting"
                @update:model-value="(value) => (form.requirements[index] = value)"
                @service="setRequirement(req.uid, $event)"
                @credential="setRequirementCredential(req.uid, $event)"
                @remove="form.requirements.splice(index, 1)"
              />
              <Button
                size="sm"
                variant="outline"
                type="button"
                data-testid="plugin-add-requirement"
                :disabled="submitting"
                @click="addRequirement"
                ><KeyRound /> Credential</Button
              >
            </CollapsibleContent>
          </Collapsible>

          <ul
            v-if="general.length"
            class="list-disc space-y-0.5 rounded-md border border-destructive/30 bg-destructive/10 px-4 py-3 pl-8 text-sm text-destructive"
            data-testid="plugin-editor-validation"
          >
            <li v-for="error in general" :key="error">{{ error }}</li>
          </ul>
        </form>
      </DialogBody>

      <DialogFooter>
        <Button variant="outline" type="button" :disabled="submitting" @click="open = false"
          >Cancel</Button
        >
        <Button
          type="submit"
          form="plugin-editor-form"
          data-testid="plugin-editor-save"
          :disabled="submitting"
        >
          <LoadingSpinner v-if="submitting" :size="12" />
          <span v-else>{{ isEdit ? 'Save' : 'Create plugin' }}</span>
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
