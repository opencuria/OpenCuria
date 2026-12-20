<script setup lang="ts">
/**
 * LoginList — the logins of a page or a workspace: test logins of the user's
 * app (test data: user name and password shown and copied) and, in the
 * desktop browser, website logins (name and user name only; filled, never
 * shown). Skipped entries of the test-login files are listed below.
 */
import { computed } from 'vue'
import { KeyRound, LockKeyhole } from '@lucide/vue'
import type { DesktopWebsiteLogin, TestLogin, TestLoginFile } from '@opencuria/client/logins'
import {
  TEST_LOGINS_NOTE,
  testLoginEntries,
  testLoginErrors,
} from '@opencuria/chat-core/testLogins'
import { Button } from '@/components/ui/button'
import CopyButton from '@/components/common/CopyButton.vue'

const props = withDefaults(
  defineProps<{
    testLogins: readonly TestLoginFile[]
    websiteLogins?: readonly DesktopWebsiteLogin[]
    /** Offer "Fill" (menus of a page), not only copying. */
    fillable?: boolean
    /** While a fill runs, every Fill waits. */
    busy?: boolean
    /** Name the file of each login (lists of several apps). */
    showPaths?: boolean
  }>(),
  { websiteLogins: () => [], fillable: false, busy: false, showPaths: false },
)

const emit = defineEmits<{
  'fill-test': [login: TestLogin]
  'fill-website': [login: DesktopWebsiteLogin]
}>()

const entries = computed(() => testLoginEntries(props.testLogins))
const errors = computed(() => testLoginErrors(props.testLogins))
</script>

<template>
  <div class="flex flex-col gap-2 text-xs" data-testid="login-list">
    <ul v-if="entries.length || websiteLogins.length" class="flex flex-col gap-1.5">
      <li
        v-for="entry in entries"
        :key="entry.key"
        class="flex flex-col gap-1 rounded-lg border border-border px-2.5 py-2"
        data-testid="login-list-test"
      >
        <div class="flex items-center gap-1.5">
          <KeyRound :size="12" class="shrink-0 text-muted-foreground" aria-hidden="true" />
          <span class="min-w-0 flex-1 truncate font-medium text-foreground">{{
            entry.login.name
          }}</span>
          <Button
            v-if="fillable"
            variant="outline"
            size="sm"
            class="h-6 px-2 text-xs"
            :disabled="busy"
            data-testid="login-list-fill-test"
            @click="emit('fill-test', entry.login)"
            >Fill</Button
          >
        </div>
        <p v-if="entry.login.note" class="text-muted-foreground">{{ entry.login.note }}</p>
        <div class="flex items-center gap-1">
          <span class="w-16 shrink-0 text-muted-foreground">User</span>
          <span class="min-w-0 flex-1 truncate font-mono" data-testid="login-list-username">{{
            entry.login.username
          }}</span>
          <CopyButton
            :text="entry.login.username"
            label="user name"
            class="h-5 w-5"
            data-testid="login-list-copy-username"
          />
        </div>
        <div class="flex items-center gap-1">
          <span class="w-16 shrink-0 text-muted-foreground">Password</span>
          <span class="min-w-0 flex-1 truncate font-mono" data-testid="login-list-password">{{
            entry.login.password
          }}</span>
          <CopyButton
            :text="entry.login.password"
            label="password"
            class="h-5 w-5"
            data-testid="login-list-copy-password"
          />
        </div>
        <p v-if="showPaths" class="truncate text-[11px] text-muted-foreground" :title="entry.path">
          {{ entry.login.origin }} · {{ entry.path }}
        </p>
      </li>
      <li
        v-for="login in websiteLogins"
        :key="login.id"
        class="flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-2"
        data-testid="login-list-website"
      >
        <LockKeyhole :size="12" class="shrink-0 text-muted-foreground" aria-hidden="true" />
        <div class="flex min-w-0 flex-1 flex-col">
          <span class="truncate font-medium text-foreground">{{ login.name }}</span>
          <span v-if="login.username" class="truncate text-muted-foreground">{{
            login.username
          }}</span>
        </div>
        <Button
          variant="outline"
          size="sm"
          class="h-6 px-2 text-xs"
          :disabled="busy"
          data-testid="login-list-fill-website"
          @click="emit('fill-website', login)"
          >Fill</Button
        >
      </li>
    </ul>
    <ul v-if="errors.length" class="flex flex-col gap-1" data-testid="login-list-errors">
      <li v-for="error in errors" :key="error" class="break-words text-destructive">
        {{ error }}
      </li>
    </ul>
    <p class="text-[11px] text-muted-foreground">{{ TEST_LOGINS_NOTE }}</p>
  </div>
</template>
