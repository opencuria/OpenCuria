<!--
  SettingsSheet — large settings modal with side navigation.

  Layout: left nav (w-60 border-r), right content. Contents are
  OpenCuria-owned panels.

  Open:  (a) global via Window event `opencuria:open-settings`
             (CustomEvent, detail `{ tab?: string }`),
           (b) controlled via v-model:open (defineModel).
  Tab selection: `resolveSettingsTab()` validates event and deep-link input.
  Tabs with only admin-editable settings are admin-only (of the organization or
  of the instance); members never see them and land on their first visible tab instead.
  Focus trap / Esc / backdrop come from Dialog (reka-ui).
-->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  Bot,
  Building2,
  Camera,
  CircleArrowUp,
  Key,
  KeyRound,
  Layers,
  Monitor,
  Plug,
  Puzzle,
  Server,
  Settings2,
  Shield,
  Sparkles,
  UserRound,
  Users,
} from '@lucide/vue'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import { lazyComponent } from '@/components/common/lazyComponent'
import { useAuthStore } from '@/stores/auth'
import { provideAutosaveBoundary } from '@/composables/useAutosave'
import { cn } from '@/lib/utils'
import {
  CLOSE_SETTINGS_EVENT,
  OPEN_SETTINGS_EVENT,
  SETTINGS_CLOSED_EVENT,
  resolveSettingsTab,
  settingsTabHref,
  type SettingsTabId,
} from '../../lib/settingsTabs'

/** A tab whose code did not load reloads the page with Settings open on that tab. */
const reloadOnTab = (): string => settingsTabHref(shownTab.value, window.location.href)
const AccountPanel = lazyComponent(() => import('./AccountPanel.vue'), reloadOnTab)
const WorkspacePolicyTab = lazyComponent(() => import('./WorkspacePolicyTab.vue'), reloadOnTab)
const MembersPanel = lazyComponent(() => import('./MembersPanel.vue'), reloadOnTab)
const ProviderConfigTab = lazyComponent(() => import('./ProviderConfigTab.vue'), reloadOnTab)
const AgentConfigTab = lazyComponent(() => import('./AgentConfigTab.vue'), reloadOnTab)
const CredentialServicesTab = lazyComponent(
  () => import('./CredentialServicesTab.vue'),
  reloadOnTab,
)
const CredentialsPanel = lazyComponent(() => import('./CredentialsPanel.vue'), reloadOnTab)
const PluginsPanel = lazyComponent(() => import('./PluginsPanel.vue'), reloadOnTab)
const ApiKeysPanel = lazyComponent(() => import('./ApiKeysPanel.vue'), reloadOnTab)
const ConnectedAppsPanel = lazyComponent(() => import('./ConnectedAppsPanel.vue'), reloadOnTab)
const CapturedImagesPanel = lazyComponent(() => import('./CapturedImagesPanel.vue'), reloadOnTab)
const RunnersPanel = lazyComponent(() => import('./RunnersPanel.vue'), reloadOnTab)
const ImageDefinitionsTab = lazyComponent(
  () => import('@/components/images/ImageDefinitionsTab.vue'),
  reloadOnTab,
)
const WindowsLicensingTab = lazyComponent(() => import('./WindowsLicensingTab.vue'), reloadOnTab)
const InstancePanel = lazyComponent(() => import('./InstancePanel.vue'), reloadOnTab)

const authStore = useAuthStore()
const flushChanges = provideAutosaveBoundary()

const open = defineModel<boolean>('open', { default: false })
const activeTab = defineModel<SettingsTabId>('tab', { default: 'general' })
/** What an open-settings event asks for; malformed fields are ignored. */
interface SettingsRequest {
  tab?: unknown
  pluginId?: string | undefined
  serviceId?: string | undefined
  credentialId?: string | undefined
  runnerId?: string | undefined
  runnerActivity?: boolean
  workspaceDraftId?: string | undefined
}

const settingsContext = ref<
  Pick<SettingsRequest, 'pluginId' | 'serviceId' | 'credentialId' | 'workspaceDraftId'> & {
    version: number
  }
>({ version: 0 })

interface SettingsNavItem {
  id: SettingsTabId
  label: string
  icon: typeof Settings2
  /** Only for admins of the organization or of the whole instance. */
  adminOnly?: 'organization' | 'instance'
}

const navItems: SettingsNavItem[] = [
  { id: 'account', label: 'Account', icon: UserRound },
  { id: 'general', label: 'General', icon: Settings2, adminOnly: 'organization' },
  { id: 'members', label: 'Members', icon: Users, adminOnly: 'organization' },
  { id: 'provider', label: 'Provider & Models', icon: Bot },
  { id: 'agents', label: 'Agents', icon: Sparkles, adminOnly: 'organization' },
  { id: 'credentials', label: 'Credentials', icon: KeyRound },
  { id: 'plugins', label: 'Plugins', icon: Puzzle },
  { id: 'api-keys', label: 'API Keys', icon: Key },
  { id: 'connected-apps', label: 'Connected Apps', icon: Plug },
  { id: 'images', label: 'Captured Images', icon: Camera },
  { id: 'runners', label: 'Runners', icon: Server, adminOnly: 'organization' },
  {
    id: 'credential-services',
    label: 'Credential Services',
    icon: Shield,
    adminOnly: 'organization',
  },
  { id: 'image-definitions', label: 'Image Definitions', icon: Layers, adminOnly: 'organization' },
  { id: 'windows', label: 'Windows', icon: Monitor, adminOnly: 'organization' },
  { id: 'instance', label: 'Instance', icon: CircleArrowUp, adminOnly: 'instance' },
]

const visibleNavItems = computed(() =>
  navItems.filter(({ adminOnly }) => {
    if (adminOnly === 'instance') return authStore.isInstanceAdmin
    return !adminOnly || authStore.isAdmin
  }),
)

/** The tab itself when the user may see it, otherwise their first visible tab. */
function allowedTab(tab: SettingsTabId): SettingsTabId {
  return visibleNavItems.value.some((item) => item.id === tab)
    ? tab
    : (visibleNavItems.value[0]?.id ?? tab)
}

/** Rendered tab: admin-only content never shows for members, however the tab was set. */
const shownTab = computed(() => allowedTab(activeTab.value))

const activeLabel = computed(
  () => visibleNavItems.value.find((item) => item.id === shownTab.value)?.label ?? 'Settings',
)

function openSheet(tab?: unknown): void {
  activeTab.value = allowedTab(resolveSettingsTab(tab))
  open.value = true
}

async function selectTab(id: SettingsTabId): Promise<void> {
  if (id !== shownTab.value && (await flushChanges())) activeTab.value = id
}

function clearCredentialsContext(kind: 'service' | 'credential' | 'finished'): void {
  // The opened service or credential is consumed; a finished flow also ends the draft link.
  const { version, workspaceDraftId } = settingsContext.value
  settingsContext.value = kind === 'finished' ? { version } : { version, workspaceDraftId }
}

const selectedRunnerId = ref<string | undefined>()
const selectedRunnerActivity = ref(false)
// Tab whose panel currently shows a detail view; detail views use the full width.
const detailTab = ref<SettingsTabId | null>(null)

function setDetailOpen(tab: SettingsTabId, isOpen: boolean): void {
  // A previous panel may report its unmount after the next panel opened a detail.
  if (isOpen) detailTab.value = tab
  else if (detailTab.value === tab) detailTab.value = null
}

watch(shownTab, (tab, previous) => {
  detailTab.value = null
  if (previous === 'runners' && tab !== 'runners') {
    selectedRunnerId.value = undefined
    selectedRunnerActivity.value = false
  }
})
watch(open, (isOpen) => {
  if (!isOpen) {
    selectedRunnerId.value = undefined
    selectedRunnerActivity.value = false
    detailTab.value = null
    settingsContext.value = { version: settingsContext.value.version + 1 }
    window.dispatchEvent(new Event(SETTINGS_CLOSED_EVENT))
  }
})

function settingsRequest(event: Event): SettingsRequest {
  const detail: unknown = event instanceof CustomEvent ? event.detail : null
  if (typeof detail !== 'object' || detail === null) return {}
  const text = (key: string): string | undefined => {
    const value: unknown = Reflect.get(detail, key)
    return typeof value === 'string' ? value : undefined
  }
  return {
    tab: Reflect.get(detail, 'tab'),
    pluginId: text('pluginId'),
    serviceId: text('serviceId'),
    credentialId: text('credentialId'),
    runnerId: text('runnerId'),
    runnerActivity: Reflect.get(detail, 'runnerActivity') === true,
    workspaceDraftId: text('workspaceDraftId'),
  }
}

async function handleSettingsEvent(event: Event): Promise<void> {
  if (open.value && !(await flushChanges())) return
  const request = settingsRequest(event)
  settingsContext.value = {
    pluginId: request.pluginId,
    serviceId: request.serviceId,
    credentialId: request.credentialId,
    workspaceDraftId: request.workspaceDraftId,
    version: settingsContext.value.version + 1,
  }
  selectedRunnerId.value = request.runnerId
  selectedRunnerActivity.value = request.runnerActivity === true
  openSheet(request.tab)
}

function onSettingsEvent(event: Event): void {
  void handleSettingsEvent(event)
}

async function setOpen(value: boolean): Promise<void> {
  if (value || (await flushChanges())) open.value = value
}

function closeSheet(): void {
  void setOpen(false)
}
onMounted(() => {
  window.addEventListener(OPEN_SETTINGS_EVENT, onSettingsEvent)
  window.addEventListener(CLOSE_SETTINGS_EVENT, closeSheet)
})

onUnmounted(() => {
  window.removeEventListener(OPEN_SETTINGS_EVENT, onSettingsEvent)
  window.removeEventListener(CLOSE_SETTINGS_EVENT, closeSheet)
})

// Keep the selected tab visible, e.g. when an admin switches to an org as member.
watch(
  shownTab,
  (tab) => {
    if (tab !== activeTab.value) activeTab.value = tab
  },
  { immediate: true },
)
</script>

<template>
  <Dialog :open="open" @update:open="setOpen">
    <!-- Width uses the Tailwind v4 important modifier (trailing `!`):
      tailwind-merge already replaces Dialog's `sm:max-w-md` / `w-full`,
      and `!` additionally guards stylesheet order if the class is ever
      concatenated without merge. -->
    <DialogContent
      aria-describedby="settings-sheet-description"
      class="max-w-[80rem]! sm:max-w-[80rem]! w-[calc(100vw-2rem)]! h-[min(54rem,80dvh)] max-h-[calc(100dvh-2rem)] rounded-2xl min-w-0 p-0 gap-0 flex flex-col md:flex-row overflow-hidden"
      data-testid="settings-sheet"
      @open-auto-focus.prevent
    >
      <DialogTitle class="sr-only">Settings</DialogTitle>
      <DialogDescription id="settings-sheet-description" class="sr-only">
        Account, organization, provider, and harness settings.
      </DialogDescription>

      <!-- Side nav: horizontal beside the close button on mobile, vertical from md -->
      <nav
        aria-label="Settings"
        class="min-w-0 max-w-full shrink-0 border-b border-border max-md:pr-12 md:w-60 md:border-b-0 md:border-r"
      >
        <!-- Mobile: horizontal chips -->
        <div
          class="flex min-w-0 max-w-full gap-1.5 overflow-x-auto p-2 md:hidden"
          role="tablist"
          aria-label="Settings tabs"
        >
          <button
            v-for="item in visibleNavItems"
            :key="item.id"
            type="button"
            role="tab"
            :aria-selected="shownTab === item.id"
            :data-testid="`settings-nav-${item.id}`"
            :class="
              cn(
                'flex shrink-0 items-center gap-1.5 rounded-full border px-3 py-1.5 text-sm font-medium transition-colors',
                shownTab === item.id
                  ? 'border-primary/40 bg-primary/10 text-primary'
                  : 'border-border text-muted-foreground hover:text-foreground',
              )
            "
            @click="selectTab(item.id)"
          >
            <component :is="item.icon" :size="14" aria-hidden="true" />
            {{ item.label }}
          </button>
        </div>

        <!-- Desktop: vertical list -->
        <ScrollArea class="hidden h-full md:block">
          <div class="flex flex-col gap-0.5 p-2" role="tablist" aria-label="Settings tabs">
            <div class="flex items-center gap-2 px-2.5 pb-2 pt-1.5">
              <Building2 :size="16" class="text-muted-foreground" aria-hidden="true" />
              <span class="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                Settings
              </span>
            </div>
            <button
              v-for="item in visibleNavItems"
              :key="item.id"
              type="button"
              role="tab"
              :aria-selected="shownTab === item.id"
              :data-testid="`settings-nav-${item.id}`"
              :class="
                cn(
                  'flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-sm font-medium transition-colors',
                  shownTab === item.id
                    ? 'bg-muted text-foreground'
                    : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground',
                )
              "
              @click="selectTab(item.id)"
            >
              <component :is="item.icon" :size="16" aria-hidden="true" />
              {{ item.label }}
            </button>
          </div>
        </ScrollArea>
      </nav>

      <!-- Content -->
      <div class="flex min-h-0 min-w-0 flex-1 flex-col">
        <div
          class="flex shrink-0 items-center justify-between gap-3 border-b border-border px-4 py-3 lg:px-6"
        >
          <h2 class="text-base font-semibold text-foreground" data-testid="settings-sheet-title">
            {{ activeLabel }}
          </h2>
        </div>
        <ScrollArea class="min-h-0 min-w-0 flex-1">
          <div
            :key="`${authStore.user?.id}:${authStore.activeOrganizationId}`"
            class="mx-auto min-w-0 w-full p-4 lg:p-6"
            :class="detailTab === shownTab ? 'max-w-none' : 'max-w-3xl'"
            role="tabpanel"
            :aria-label="activeLabel"
          >
            <AccountPanel v-if="open && shownTab === 'account'" />
            <WorkspacePolicyTab v-else-if="open && shownTab === 'general'" />
            <MembersPanel v-else-if="open && shownTab === 'members'" />
            <ProviderConfigTab v-else-if="open && shownTab === 'provider'" />
            <AgentConfigTab v-else-if="open && shownTab === 'agents'" />
            <CredentialsPanel
              v-else-if="open && shownTab === 'credentials'"
              :initial-service-id="settingsContext.serviceId"
              :initial-credential-id="settingsContext.credentialId"
              :workspace-draft-id="settingsContext.workspaceDraftId"
              :context-version="settingsContext.version"
              @context-consumed="clearCredentialsContext"
            />
            <PluginsPanel
              v-else-if="open && shownTab === 'plugins'"
              :initial-plugin-id="settingsContext.pluginId"
              :context-version="settingsContext.version"
              @detail-change="setDetailOpen('plugins', $event)"
            />
            <ApiKeysPanel v-else-if="open && shownTab === 'api-keys'" />
            <ConnectedAppsPanel v-else-if="open && shownTab === 'connected-apps'" />
            <CapturedImagesPanel v-else-if="open && shownTab === 'images'" />
            <RunnersPanel
              v-else-if="open && shownTab === 'runners'"
              :runner-id="selectedRunnerId"
              :runner-activity="selectedRunnerActivity"
              :context-version="settingsContext.version"
              @detail-change="setDetailOpen('runners', $event)"
            />
            <CredentialServicesTab v-else-if="open && shownTab === 'credential-services'" />
            <ImageDefinitionsTab v-else-if="open && shownTab === 'image-definitions'" />
            <WindowsLicensingTab v-else-if="open && shownTab === 'windows'" />
            <InstancePanel v-else-if="open && shownTab === 'instance'" />
          </div>
        </ScrollArea>
      </div>
    </DialogContent>
  </Dialog>
</template>
