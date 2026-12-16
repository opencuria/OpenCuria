<script setup lang="ts">
import { ref } from 'vue'
import type { RunnerCreateResult } from '@opencuria/client/types/runners'
import { useAuthStore } from '@/stores/auth'
import { useRunnerStore } from '@/stores/runners'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import RunnerTokenReveal from './RunnerTokenReveal.vue'

const runnerStore = useRunnerStore()
const authStore = useAuthStore()

const open = ref(false)
const name = ref('')
/** Instance admins may register a runner that serves every organization. */
const instance = ref(false)
const created = ref<RunnerCreateResult | null>(null)
const submitting = ref(false)

async function handleSubmit(): Promise<void> {
  submitting.value = true
  const result = await runnerStore.createRunner(
    name.value,
    authStore.isInstanceAdmin && instance.value,
  )
  submitting.value = false

  if (result) {
    created.value = result
  }
}

function handleClose(): void {
  open.value = false
  setTimeout(() => {
    name.value = ''
    instance.value = false
    created.value = null
  }, 200)
}
</script>

<template>
  <Dialog :open="open" @update:open="(v) => (v ? (open = true) : handleClose())">
    <DialogTrigger as-child>
      <Button size="sm" @click="open = true"> Register Runner </Button>
    </DialogTrigger>

    <DialogContent>
      <DialogHeader>
        <DialogTitle>Register Runner</DialogTitle>
        <DialogDescription>
          Register a new runner instance. You'll receive an API token — save it, it's shown only
          once.
        </DialogDescription>
      </DialogHeader>

      <DialogBody>
        <form
          v-if="!created"
          id="create-runner-form"
          class="flex flex-col gap-4"
          @submit.prevent="handleSubmit"
        >
          <div>
            <label class="text-sm font-medium text-foreground mb-1.5 block">Name</label>
            <Input v-model="name" placeholder="e.g. dev-runner-01" />
            <p class="text-xs text-muted-foreground mt-1">
              Optional. A friendly name for this runner.
            </p>
          </div>
          <div v-if="authStore.isInstanceAdmin" class="flex items-center justify-between gap-3">
            <div class="space-y-1">
              <Label for="create-instance-runner">Instance runner</Label>
              <p class="text-xs text-muted-foreground">Serves all organizations.</p>
            </div>
            <Switch id="create-instance-runner" v-model="instance" />
          </div>
        </form>

        <RunnerTokenReveal
          v-else
          :result="created"
          command-label="Install on a Linux host with KVM"
        />
      </DialogBody>

      <DialogFooter v-if="!created">
        <Button variant="outline" type="button" @click="handleClose"> Cancel </Button>
        <Button type="submit" form="create-runner-form" :disabled="submitting">
          {{ submitting ? 'Registering…' : 'Register' }}
        </Button>
      </DialogFooter>
      <DialogFooter v-else>
        <Button @click="handleClose">Done</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
