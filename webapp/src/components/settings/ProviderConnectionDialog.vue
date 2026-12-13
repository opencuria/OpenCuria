<!-- Account picker and provider-specific account editor. -->
<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { providerMeta } from './providerMeta'
import BedrockCredentialFields from './provider/BedrockCredentialFields.vue'
import ChatGptConnect from './provider/ChatGptConnect.vue'
import ClaudeTokenFields from './provider/ClaudeTokenFields.vue'
import ProviderAccountConfirm from './provider/ProviderAccountConfirm.vue'
import ProviderAccountList from './provider/ProviderAccountList.vue'
import ProviderSecretField from './provider/ProviderSecretField.vue'
import {
  chatGptOAuthOutcome,
  providerAccountForm,
  providerAccountKeyRequired,
  providerAccountPayload,
  providerAccountShareable,
  sharedAccountNote,
  unsharePayload,
  type ProviderAccountForm,
  type ProviderAccountProvider,
  type ProviderAccount,
  type ProviderAccountInput,
} from '@opencuria/chat-core/providerAccounts'
import {
  cancelChatGptOAuth,
  createProviderAccount,
  deleteProviderAccount,
  getChatGptOAuthStatus,
  notifyProviderAccountsChanged,
  selectProviderAccount,
  startChatGptOAuth,
  updateProviderAccount,
} from '@/services/harness.api'

const props = withDefaults(
  defineProps<{
    provider: ProviderAccountProvider | null
    accounts?: ProviderAccount[]
    isAdmin?: boolean
  }>(),
  { accounts: () => [], isAdmin: false },
)
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ changed: [] }>()

const meta = computed(() => providerMeta(props.provider))
const selectedAccount = ref<ProviderAccount | null>(null)
const creating = ref(false)
const saving = ref(false)
const dialogError = ref<string | null>(null)
const confirmAction = ref<'delete' | 'unshare' | null>(null)
const form = ref<ProviderAccountForm>(providerAccountForm(props.provider ?? 'openrouter'))
const oauthPending = ref(false)
const oauthFlowId = ref<string | null>(null)
const oauthUserCode = ref('')
const oauthVerificationUrl = ref('')
const oauthError = ref<string | null>(null)
let pollTimer: ReturnType<typeof setTimeout> | null = null
let pollIntervalSec = 5
let dialogGeneration = 0

const isEditing = computed(() => creating.value || selectedAccount.value !== null)
const canEdit = computed(() => creating.value || Boolean(selectedAccount.value?.can_manage))
const secretHint = computed(() => selectedAccount.value?.api_key_hint ?? '')
const keyRequired = computed(() => {
  const provider = props.provider
  return (
    provider !== null && providerAccountKeyRequired(provider, form.value, selectedAccount.value)
  )
})
/** Only a saved account has a secret that a blank field keeps. */
const hasSavedSecret = computed(() => Boolean(selectedAccount.value?.connected))
const keepSecretPlaceholder = computed(() =>
  hasSavedSecret.value ? 'Leave blank to keep existing' : '',
)
const keyHint = computed(() =>
  keyRequired.value
    ? 'Enter the key again to use it with the new base URL.'
    : 'Leave blank to keep the saved key.',
)
const showShareToggle = computed(() => {
  const provider = props.provider
  return props.isAdmin && provider !== null && providerAccountShareable(provider)
})
/** Saving a shared account as personal asks first: it is an unshare. */
const unshareOnSave = computed(
  () => selectedAccount.value?.scope === 'organization' && props.isAdmin && !form.value.shared,
)
const shareNote = computed(() =>
  props.provider && form.value.shared ? sharedAccountNote(props.provider) : undefined,
)

function resetForm(account: ProviderAccount | null = null, isCreating = false): void {
  stopPolling()
  void cancelOAuth()
  dialogGeneration += 1
  selectedAccount.value = account
  creating.value = isCreating
  dialogError.value = null
  confirmAction.value = null
  form.value = providerAccountForm(props.provider ?? 'openrouter', account)
  oauthPending.value = false
  oauthFlowId.value = null
  oauthUserCode.value = ''
  oauthVerificationUrl.value = ''
  oauthError.value = null
}

function openCreateForm(): void {
  resetForm(null, true)
}

function openEditForm(account: ProviderAccount): void {
  resetForm(account)
}

function payloadForAccount(): ProviderAccountInput | null {
  if (!props.provider) return null
  const result = providerAccountPayload(props.provider, form.value, {
    isAdmin: props.isAdmin,
    account: selectedAccount.value,
  })
  if ('error' in result) {
    dialogError.value = result.error
    return null
  }
  return result.payload
}

/** Save the form as a changed or new account; false when ChatGPT signs in instead. */
async function persistAccount(
  provider: ProviderAccountProvider,
  payload: ProviderAccountInput,
): Promise<boolean> {
  if (selectedAccount.value) {
    await updateProviderAccount(provider, selectedAccount.value.id, payload)
    return true
  }
  if (provider !== 'chatgpt') {
    await createProviderAccount(provider, payload)
    return true
  }
  await startChatGptAuthorization()
  return false
}

async function saveAccount(): Promise<void> {
  if (!props.provider || !canEdit.value || saving.value) return
  dialogError.value = null
  if (unshareOnSave.value) {
    confirmAction.value = 'unshare'
    return
  }
  const payload = payloadForAccount()
  if (!payload) return
  saving.value = true
  try {
    if (!(await persistAccount(props.provider, payload))) return
    resetForm()
    notifyProviderAccountsChanged()
    emit('changed')
  } catch (error: unknown) {
    dialogError.value = error instanceof Error ? error.message : 'Failed to save account'
  } finally {
    saving.value = false
  }
}

async function selectAccount(accountId: string | null): Promise<void> {
  if (!props.provider) return
  saving.value = true
  dialogError.value = null
  try {
    await selectProviderAccount(props.provider, accountId)
    notifyProviderAccountsChanged()
    emit('changed')
  } catch (error: unknown) {
    dialogError.value = error instanceof Error ? error.message : 'Failed to change active account'
  } finally {
    saving.value = false
  }
}

async function deleteAccount(): Promise<void> {
  if (!props.provider || !selectedAccount.value?.can_manage) return
  saving.value = true
  dialogError.value = null
  try {
    await deleteProviderAccount(props.provider, selectedAccount.value.id)
    notifyProviderAccountsChanged()
    emit('changed')
    resetForm()
  } catch (error: unknown) {
    dialogError.value = error instanceof Error ? error.message : 'Failed to delete account'
  } finally {
    saving.value = false
    confirmAction.value = null
  }
}

function askToUnshare(): void {
  if (!props.isAdmin || !selectedAccount.value?.can_manage) return
  confirmAction.value = 'unshare'
}

async function confirmUnshare(): Promise<void> {
  const account = selectedAccount.value
  if (!props.provider || !account) return
  saving.value = true
  dialogError.value = null
  try {
    const payload = payloadForAccount()
    if (!payload) return
    await updateProviderAccount(props.provider, account.id, unsharePayload(props.provider, payload))
    notifyProviderAccountsChanged()
    emit('changed')
    resetForm()
  } catch (error: unknown) {
    dialogError.value = error instanceof Error ? error.message : 'Failed to unshare account'
  } finally {
    saving.value = false
    confirmAction.value = null
  }
}

function stopPolling(): void {
  if (pollTimer) clearTimeout(pollTimer)
  pollTimer = null
}

/** Keep polling, finish the sign-in, or show why it ended. */
function applyOAuthOutcome(outcome: ReturnType<typeof chatGptOAuthOutcome>): void {
  if (outcome === 'pending') {
    pollTimer = setTimeout(() => void pollOAuth(), pollIntervalSec * 1000)
    return
  }
  if (outcome === 'connected') {
    notifyProviderAccountsChanged()
    emit('changed')
    resetForm()
    return
  }
  oauthPending.value = false
  oauthError.value = outcome === 'cancelled' ? null : outcome.error
}

async function pollOAuth(): Promise<void> {
  const flowId = oauthFlowId.value
  if (!flowId) return
  const generation = dialogGeneration
  try {
    const outcome = chatGptOAuthOutcome((await getChatGptOAuthStatus(flowId)).status)
    if (generation !== dialogGeneration || flowId !== oauthFlowId.value) return
    stopPolling()
    applyOAuthOutcome(outcome)
  } catch (error: unknown) {
    if (generation !== dialogGeneration || flowId !== oauthFlowId.value) return
    stopPolling()
    oauthPending.value = false
    oauthError.value = error instanceof Error ? error.message : 'OAuth polling failed'
  }
}

async function startChatGptAuthorization(): Promise<void> {
  if (!props.provider || props.provider !== 'chatgpt') return
  oauthError.value = null
  const generation = dialogGeneration
  await cancelOAuth()
  stopPolling()
  saving.value = true
  try {
    const result = await startChatGptOAuth({
      label: form.value.label.trim(),
      shared: props.isAdmin && form.value.shared,
      ...(selectedAccount.value ? { account_id: selectedAccount.value.id } : {}),
    })
    if (!result.flow_id) throw new Error('OAuth flow could not be scoped to this account.')
    if (generation !== dialogGeneration || !open.value) {
      await cancelChatGptOAuth(result.flow_id).catch(() => undefined)
      return
    }
    oauthFlowId.value = result.flow_id
    oauthUserCode.value = result.user_code
    oauthVerificationUrl.value = result.verification_url
    pollIntervalSec = Math.max(1, result.interval)
    oauthPending.value = true
    stopPolling()
    pollTimer = setTimeout(() => void pollOAuth(), pollIntervalSec * 1000)
  } catch (error: unknown) {
    oauthPending.value = false
    oauthError.value = error instanceof Error ? error.message : 'Failed to start OAuth'
  } finally {
    saving.value = false
  }
}

async function cancelOAuth(): Promise<void> {
  const flowId = oauthFlowId.value
  oauthFlowId.value = null
  if (flowId) await cancelChatGptOAuth(flowId).catch(() => undefined)
}

async function closeDialog(nextOpen: boolean): Promise<void> {
  if (!nextOpen && saving.value) return
  open.value = nextOpen
  if (!nextOpen) {
    stopPolling()
    await cancelOAuth()
    resetForm()
  }
}

watch(
  () => [open.value, props.provider] as const,
  ([isOpen], previous) => {
    if (isOpen && !previous?.[0]) resetForm()
    if (!isOpen && previous?.[0]) {
      stopPolling()
      void cancelOAuth()
      resetForm()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  stopPolling()
  void cancelOAuth()
})
</script>

<template>
  <Dialog :open="open" @update:open="closeDialog">
    <DialogContent class="sm:max-w-lg">
      <DialogHeader v-if="meta">
        <DialogTitle>{{ meta.name }} accounts</DialogTitle>
        <DialogDescription
          >Choose which account new responses use, or manage an account.</DialogDescription
        >
      </DialogHeader>

      <DialogBody v-if="meta" class="max-h-[70vh] space-y-4 overflow-y-auto">
        <p v-if="dialogError" class="text-sm text-destructive">{{ dialogError }}</p>

        <ProviderAccountList
          v-if="!isEditing"
          :accounts="accounts"
          :saving="saving"
          @use="selectAccount"
          @edit="openEditForm"
          @add="openCreateForm"
        />

        <template v-else>
          <Button size="sm" variant="ghost" class="-ml-2" :disabled="saving" @click="resetForm()"
            >← Accounts</Button
          >
          <div class="space-y-2">
            <Label for="account-label">Account name</Label>
            <Input
              id="account-label"
              v-model="form.label"
              autocomplete="off"
              placeholder="e.g. Personal or Production"
            />
          </div>
          <label v-if="showShareToggle" class="flex items-center gap-2 text-sm">
            <Checkbox
              v-model="form.shared"
              :disabled="Boolean(selectedAccount && !selectedAccount.can_manage)"
              data-testid="account-shared"
            />
            Share with this organization
          </label>
          <p
            v-if="showShareToggle && shareNote"
            class="text-xs text-muted-foreground"
            data-testid="account-shared-note"
          >
            {{ shareNote }}
          </p>
          <p
            v-if="!isAdmin && selectedAccount?.scope === 'personal'"
            class="text-xs text-muted-foreground"
          >
            Only you can use this account.
          </p>

          <template v-if="provider === 'openrouter'">
            <ProviderSecretField
              id="openrouter-api-key"
              v-model="form.apiKey"
              label="API key"
              :placeholder="secretHint ? `Saved key (${secretHint})` : 'sk-or-…'"
              :has-saved-secret="hasSavedSecret"
              :required="keyRequired"
              :hint="keyHint"
            />
            <div class="space-y-2">
              <Label for="openrouter-base-url">Base URL</Label
              ><Input
                id="openrouter-base-url"
                v-model="form.baseUrl"
                type="url"
                placeholder="https://openrouter.ai/api/v1"
              />
            </div>
          </template>

          <ChatGptConnect
            v-else-if="provider === 'chatgpt'"
            :pending="oauthPending"
            :user-code="oauthUserCode"
            :verification-url="oauthVerificationUrl"
            :error="oauthError"
            :saving="saving"
            :ready="!!form.label.trim()"
            :reconnect="selectedAccount !== null"
            @connect="startChatGptAuthorization"
          />

          <template v-else-if="provider === 'openai-compatible'">
            <div class="space-y-2">
              <Label for="openai-compatible-base-url">Base URL</Label
              ><Input
                id="openai-compatible-base-url"
                v-model="form.baseUrl"
                type="url"
                autocomplete="off"
                placeholder="https://my-host:8000/v1"
              />
            </div>
            <ProviderSecretField
              id="openai-compatible-api-key"
              v-model="form.apiKey"
              label="API key (optional)"
              :placeholder="secretHint ? `Saved key (${secretHint})` : 'Optional API key'"
              :has-saved-secret="hasSavedSecret"
              :required="keyRequired"
              :hint="keyHint"
            />
            <div class="space-y-2">
              <Label for="openai-compatible-models">Models (one per line)</Label
              ><Textarea
                id="openai-compatible-models"
                v-model="form.modelsText"
                rows="4"
                placeholder="ui-tars-1.5-7b&#10;my-grounding-model"
              />
            </div>
          </template>

          <ClaudeTokenFields
            v-else-if="provider === 'claude-agent'"
            v-model:auth-type="form.claudeAuthType"
            v-model:token="form.claudeToken"
            :keeps-token="
              Boolean(selectedAccount?.connected) &&
              selectedAccount?.auth_type === form.claudeAuthType
            "
          />

          <BedrockCredentialFields
            v-else-if="provider === 'amazon-bedrock'"
            v-model:auth-method="form.bedrockAuthMethod"
            v-model:access-key-id="form.accessKeyId"
            v-model:secret-access-key="form.secretAccessKey"
            v-model:session-token="form.sessionToken"
            v-model:bearer-token="form.bearerToken"
            v-model:region="form.region"
            :keep-secret-placeholder="keepSecretPlaceholder"
          />

          <ProviderAccountConfirm
            v-if="confirmAction"
            :action="confirmAction"
            :saving="saving"
            @confirm="confirmAction === 'delete' ? deleteAccount() : confirmUnshare()"
            @cancel="confirmAction = null"
          />
        </template>
      </DialogBody>

      <DialogFooter v-if="meta" class="gap-2 sm:justify-between">
        <div class="flex gap-2">
          <Button
            v-if="isEditing && selectedAccount?.can_manage && !confirmAction"
            type="button"
            variant="ghost"
            class="text-destructive hover:text-destructive"
            :disabled="saving"
            data-testid="delete-account"
            @click="confirmAction = 'delete'"
            >Delete</Button
          >
          <Button
            v-if="
              isEditing &&
              selectedAccount?.scope === 'organization' &&
              selectedAccount.can_manage &&
              isAdmin &&
              !confirmAction
            "
            type="button"
            variant="ghost"
            :disabled="saving"
            data-testid="unshare-account"
            @click="askToUnshare"
            >Unshare</Button
          >
        </div>
        <div class="flex gap-2">
          <Button
            type="button"
            variant="outline"
            :disabled="saving"
            @click="isEditing ? resetForm() : closeDialog(false)"
            >{{ isEditing ? 'Back' : 'Close' }}</Button
          >
          <Button
            v-if="isEditing && canEdit && (provider !== 'chatgpt' || selectedAccount)"
            type="button"
            :disabled="saving"
            data-testid="save-provider-account"
            @click="saveAccount"
            ><LoadingSpinner v-if="saving" :size="12" /><span v-else>{{
              selectedAccount ? 'Save changes' : 'Add account'
            }}</span></Button
          >
        </div>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
