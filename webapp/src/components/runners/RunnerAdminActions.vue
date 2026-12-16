<!--
  RunnerAdminActions — admin menu of a runner: rotate its token (revokes the
  old one and its connection), delete a runner that never hosted a workspace,
  and, for instance admins who administer the organization, share it with all
  organizations or move an instance runner to this one.
-->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { Building2, Globe, KeyRound, MoreHorizontal, Trash2 } from '@lucide/vue'
import type { Runner, RunnerCreateResult } from '@opencuria/client/types/runners'
import { isInstanceRunner } from '@opencuria/chat-core/runnerAccess'
import { useAuthStore } from '@/stores/auth'
import { useRunnerStore } from '@/stores/runners'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import RunnerTokenReveal from './RunnerTokenReveal.vue'

const props = defineProps<{ runner: Runner }>()
const emit = defineEmits<{ deleted: [] }>()
const runnerStore = useRunnerStore()
const auth = useAuthStore()

const dialog = ref<'rotate' | 'delete' | 'scope' | null>(null)
const busy = ref(false)
const rotated = ref<RunnerCreateResult | null>(null)
const shared = computed(() => isInstanceRunner(props.runner))
/** Moving between the organization and the instance takes both roles. */
const canMove = computed(() => auth.isAdmin && auth.isInstanceAdmin)

function close(): void {
  if (busy.value) return
  dialog.value = null
  rotated.value = null
}

async function rotate(): Promise<void> {
  busy.value = true
  rotated.value = await runnerStore.rotateRunnerToken(props.runner.id)
  busy.value = false
}

async function move(): Promise<void> {
  busy.value = true
  const moved = await runnerStore.setRunnerInstance(props.runner.id, !shared.value)
  busy.value = false
  if (moved) dialog.value = null
}

async function remove(): Promise<void> {
  busy.value = true
  const deleted = await runnerStore.deleteRunner(props.runner.id)
  busy.value = false
  if (!deleted) return
  dialog.value = null
  emit('deleted')
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child
      ><Button
        variant="outline"
        size="icon-sm"
        aria-label="Runner actions"
        data-testid="runner-actions"
        ><MoreHorizontal /></Button
    ></DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem data-testid="rotate-runner-token" @select="dialog = 'rotate'"
        ><KeyRound />Rotate token</DropdownMenuItem
      >
      <DropdownMenuItem v-if="canMove" data-testid="move-runner" @select="dialog = 'scope'"
        ><component :is="shared ? Building2 : Globe" />{{
          shared ? 'Move to this organization' : 'Share with all organizations'
        }}</DropdownMenuItem
      >
      <DropdownMenuItem
        variant="destructive"
        data-testid="delete-runner"
        @select="dialog = 'delete'"
        ><Trash2 />Delete runner</DropdownMenuItem
      >
    </DropdownMenuContent>
  </DropdownMenu>

  <Dialog :open="dialog === 'rotate'" @update:open="(open) => !open && close()">
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Rotate runner token</DialogTitle>
        <DialogDescription>
          The current token stops working and the runner disconnects until its host uses the new
          one.
        </DialogDescription>
      </DialogHeader>
      <DialogBody v-if="rotated">
        <RunnerTokenReveal :result="rotated" command-label="Run on the runner host to apply it" />
      </DialogBody>
      <DialogFooter>
        <template v-if="rotated"><Button @click="close">Done</Button></template>
        <template v-else>
          <Button variant="outline" :disabled="busy" @click="close">Cancel</Button>
          <Button :disabled="busy" data-testid="confirm-rotate-token" @click="rotate">
            {{ busy ? 'Rotating…' : 'Rotate token' }}
          </Button>
        </template>
      </DialogFooter>
    </DialogContent>
  </Dialog>

  <Dialog :open="dialog === 'scope'" @update:open="(open) => !open && close()">
    <DialogContent class="max-w-sm">
      <DialogHeader>
        <DialogTitle>{{
          shared ? 'Move to this organization?' : 'Share with all organizations?'
        }}</DialogTitle>
        <DialogDescription v-if="shared">
          Only this organization can use <strong>{{ runner.name || runner.id.slice(0, 8) }}</strong>
          then, managed by its admins. Not possible while other organizations still use it.
        </DialogDescription>
        <DialogDescription v-else>
          Every organization can use <strong>{{ runner.name || runner.id.slice(0, 8) }}</strong>
          then, managed by instance admins.
        </DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button variant="outline" :disabled="busy" @click="close">Cancel</Button>
        <Button :disabled="busy" data-testid="confirm-move-runner" @click="move">
          {{ busy ? 'Moving…' : shared ? 'Move' : 'Share' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>

  <Dialog :open="dialog === 'delete'" @update:open="(open) => !open && close()">
    <DialogContent class="max-w-sm">
      <DialogHeader>
        <DialogTitle>Delete this runner?</DialogTitle>
        <DialogDescription>
          <strong>{{ runner.name || runner.id.slice(0, 8) }}</strong> and its images are removed and
          its token stops working. Runners that hosted workspaces cannot be deleted; rotate their
          token instead.
        </DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button variant="outline" :disabled="busy" @click="close">Cancel</Button>
        <Button
          variant="destructive"
          :disabled="busy"
          data-testid="confirm-delete-runner"
          @click="remove"
          ><Trash2 />{{ busy ? 'Deleting…' : 'Delete runner' }}</Button
        >
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
