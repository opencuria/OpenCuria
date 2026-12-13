<script setup lang="ts">
import { ref } from 'vue'
import type { RunnerCreateResult } from '@opencuria/client/types/runners'
import { useRunnerStore } from '@/stores/runners'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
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

const open = ref(false)
const name = ref('')
const created = ref<RunnerCreateResult | null>(null)
const submitting = ref(false)

async function handleSubmit(): Promise<void> {
  submitting.value = true
  const result = await runnerStore.createRunner(name.value)
  submitting.value = false

  if (result) {
    created.value = result
  }
}

function handleClose(): void {
  open.value = false
  setTimeout(() => {
    name.value = ''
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
