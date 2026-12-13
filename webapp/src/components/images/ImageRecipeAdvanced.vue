<!-- The Advanced part of an image recipe: environment variables and init script. -->
<script setup lang="ts">
import { ChevronDown } from '@lucide/vue'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'

defineProps<{ envValid: boolean; initScriptHint: string }>()

const open = defineModel<boolean>('open', { required: true })
const envVars = defineModel<string>('envVars', { required: true })
const initScript = defineModel<string>('initScript', { required: true })
</script>

<template>
  <Collapsible v-model:open="open">
    <CollapsibleTrigger
      class="inline-flex items-center gap-1 rounded-sm text-sm font-medium text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      data-testid="image-definition-advanced"
    >
      Advanced
      <ChevronDown
        class="size-4 transition-transform"
        :class="{ 'rotate-180': open }"
        aria-hidden="true"
      />
    </CollapsibleTrigger>
    <CollapsibleContent class="space-y-4 pt-4">
      <div class="space-y-1.5">
        <Label for="image-definition-env">Environment variables</Label>
        <Textarea
          id="image-definition-env"
          v-model="envVars"
          :rows="3"
          class="font-mono"
          placeholder="KEY=value"
          :aria-invalid="!envValid || undefined"
        />
        <p v-if="!envValid" class="text-xs text-destructive">One KEY=value per line.</p>
      </div>
      <div class="space-y-1.5">
        <Label for="image-definition-script">Init script</Label>
        <Textarea
          id="image-definition-script"
          v-model="initScript"
          :rows="6"
          class="font-mono"
          :placeholder="initScriptHint"
        />
      </div>
    </CollapsibleContent>
  </Collapsible>
</template>
