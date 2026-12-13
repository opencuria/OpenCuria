<script setup lang="ts">
/** Repositories to clone: a URL field with Add, and the added ones as removable chips. */
import { X } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { withRepository } from './repositoryList'

const repos = defineModel<string[]>('repos', { required: true })
/** The URL typed but not added yet; the dialog adds it when it saves. */
const pending = defineModel<string>('pending', { required: true })

function add(): void {
  const next = withRepository(repos.value, pending.value)
  if (!next) return
  repos.value = next
  pending.value = ''
}

function remove(index: number): void {
  repos.value = repos.value.filter((_, item) => item !== index)
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter') return
  event.preventDefault()
  add()
}
</script>

<template>
  <div>
    <label class="text-sm font-medium text-foreground mb-1.5 block"
      >Repositories <span class="text-muted-foreground font-normal">(optional)</span></label
    >
    <div class="flex gap-2">
      <Input
        v-model="pending"
        placeholder="https://github.com/owner/repo"
        class="flex-1"
        @keydown="onKeydown"
      />
      <Button type="button" variant="outline" @click="add">Add</Button>
    </div>
    <div v-if="repos.length" class="flex flex-wrap gap-2 mt-2">
      <span
        v-for="(repo, i) in repos"
        :key="repo"
        class="inline-flex items-center gap-1 px-2 py-1 text-xs rounded-sm bg-muted text-foreground"
      >
        {{ repo.split('/').slice(-1)[0] || repo }}
        <button
          type="button"
          class="text-muted-foreground hover:text-foreground cursor-pointer"
          @click="remove(i)"
        >
          <X :size="12" />
        </button>
      </span>
    </div>
  </div>
</template>
