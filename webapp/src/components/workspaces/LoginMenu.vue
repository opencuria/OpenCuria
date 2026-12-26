<script setup lang="ts">
/**
 * LoginMenu — the "Logins" button of a preview or desktop toolbar: the logins
 * that fit the page shown, to fill or copy. Its owner loads them when the menu
 * opens (`open`) and fills them; this component only shows them. A long list
 * scrolls below the page's origin.
 */
import { ref } from 'vue'
import { KeyRound } from '@lucide/vue'
import type { DesktopWebsiteLogin, TestLogin, TestLoginFile } from '@opencuria/client/logins'
import { TEST_LOGINS_FILE } from '@opencuria/chat-core/testLogins'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import LoginList from './LoginList.vue'

withDefaults(
  defineProps<{
    /** The page's origin; null while none is open. */
    origin: string | null
    testLogins: readonly TestLoginFile[]
    websiteLogins?: readonly DesktopWebsiteLogin[]
    loading: boolean
    error: string
    busy?: boolean
    disabled?: boolean
  }>(),
  { websiteLogins: () => [], busy: false, disabled: false },
)

const emit = defineEmits<{
  open: []
  'fill-test': [login: TestLogin]
  'fill-website': [login: DesktopWebsiteLogin]
}>()

const open = ref(false)

function setOpen(value: boolean): void {
  open.value = value
  if (value) emit('open')
}
</script>

<template>
  <Popover :open="open" @update:open="setOpen">
    <PopoverTrigger as-child>
      <Button
        variant="ghost"
        size="icon-sm"
        class="h-6 w-6"
        title="Logins"
        aria-label="Logins"
        :disabled="disabled"
        data-testid="login-menu"
      >
        <KeyRound :size="12" />
      </Button>
    </PopoverTrigger>
    <PopoverContent align="end" class="w-80 p-3" data-testid="login-menu-content">
      <div class="mb-2 flex items-baseline justify-between gap-2">
        <span class="text-xs font-medium text-foreground">Logins</span>
        <span
          v-if="origin"
          class="truncate font-mono text-[11px] text-muted-foreground"
          data-testid="login-menu-origin"
          >{{ origin }}</span
        >
      </div>
      <div v-if="loading" class="flex justify-center py-3">
        <LoadingSpinner :size="16" />
      </div>
      <p v-else-if="error" class="text-xs text-destructive" data-testid="login-menu-error">
        {{ error }}
      </p>
      <p
        v-else-if="origin === null"
        class="text-xs text-muted-foreground"
        data-testid="login-menu-no-page"
      >
        Open a page in the browser first.
      </p>
      <template v-else>
        <p
          v-if="!testLogins.some((file) => file.logins.length) && !websiteLogins.length"
          class="mb-2 text-xs text-muted-foreground"
          data-testid="login-menu-empty"
        >
          No logins for this page. Test logins of your app go into
          <code class="font-mono">{{ TEST_LOGINS_FILE }}</code> in its repository.
        </p>
        <LoginList
          :test-logins="testLogins"
          :website-logins="websiteLogins"
          :busy="busy"
          fillable
          class="-mx-3 -mb-3 min-h-0 overflow-y-auto px-3 pb-3"
          @fill-test="(login) => emit('fill-test', login)"
          @fill-website="(login) => emit('fill-website', login)"
        />
      </template>
    </PopoverContent>
  </Popover>
</template>
