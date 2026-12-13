<!-- Base image of an image recipe: a preset, or another Ubuntu version. -->
<script setup lang="ts">
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { BASE_DISTRO_PRESETS, baseDistroLabel } from '@opencuria/chat-core/imageDefinitionLifecycle'

defineProps<{ customInvalid: boolean }>()

const preset = defineModel<string>('preset', { required: true })
const custom = defineModel<string>('custom', { required: true })
</script>

<template>
  <div class="grid gap-4 sm:grid-cols-2">
    <div class="space-y-1.5">
      <Label for="image-definition-base">Base image</Label>
      <Select v-model="preset">
        <SelectTrigger id="image-definition-base" class="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="option in BASE_DISTRO_PRESETS" :key="option" :value="option">
            {{ baseDistroLabel(option) }}
          </SelectItem>
          <SelectItem value="custom">Other…</SelectItem>
        </SelectContent>
      </Select>
    </div>
    <div v-if="preset === 'custom'" class="space-y-1.5">
      <Label for="image-definition-custom-base">Ubuntu version</Label>
      <Input
        id="image-definition-custom-base"
        v-model="custom"
        class="font-mono"
        placeholder="ubuntu:25.04"
        :aria-invalid="customInvalid || undefined"
      />
      <p v-if="customInvalid" class="text-xs text-destructive">Use ubuntu:&lt;version&gt;.</p>
    </div>
  </div>
</template>
