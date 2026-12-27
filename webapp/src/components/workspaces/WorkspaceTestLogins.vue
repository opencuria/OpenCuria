<script setup lang="ts">
/**
 * WorkspaceTestLogins — the test logins of the workspace's apps, read from
 * each repository's `.opencuria/test-logins.json` while the workspace runs:
 * user names and passwords to see and copy, and the entries that were skipped.
 */
import { errorMessage } from '@opencuria/client/failures'
import { onMounted, ref } from 'vue'
import type { TestLoginFile } from '@opencuria/client/logins'
import { TEST_LOGINS_FILE } from '@opencuria/chat-core/testLogins'
import { workspaceTestLogins } from '@/services/logins.api'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import LoginList from './LoginList.vue'

const props = defineProps<{ workspaceId: string }>()

const files = ref<TestLoginFile[]>([])
const loading = ref(true)
const error = ref('')

onMounted(async () => {
  try {
    files.value = (await workspaceTestLogins(props.workspaceId)).files
  } catch (e: unknown) {
    error.value = errorMessage(e, 'Could not load the test logins.')
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <section class="flex flex-col gap-1.5" data-testid="workspace-test-logins">
    <span class="font-medium text-foreground">Test logins</span>
    <div v-if="loading" class="flex justify-center py-1">
      <LoadingSpinner :size="14" />
    </div>
    <p v-else-if="error" class="text-destructive" data-testid="workspace-test-logins-error">
      {{ error }}
    </p>
    <p
      v-else-if="!files.length"
      class="text-muted-foreground"
      data-testid="workspace-test-logins-empty"
    >
      None yet. Test accounts of your app go into
      <code class="font-mono">{{ TEST_LOGINS_FILE }}</code> in its repository.
    </p>
    <LoginList v-else :test-logins="files" show-paths />
  </section>
</template>
