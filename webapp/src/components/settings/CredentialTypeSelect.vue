<script setup lang="ts" generic="T extends string">
/** The kind of credential a new organization service stores. */
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

defineProps<{
  options: readonly { value: T; label: string }[]
}>()

const type = defineModel<T>({ required: true })
</script>

<template>
  <div class="space-y-2">
    <Label>Credential Type</Label
    ><Select v-model="type"
      ><SelectTrigger><SelectValue /></SelectTrigger
      ><SelectContent
        ><SelectItem v-for="option in options" :key="option.value" :value="option.value">{{
          option.label
        }}</SelectItem></SelectContent
      ></Select
    >
  </div>
</template>
