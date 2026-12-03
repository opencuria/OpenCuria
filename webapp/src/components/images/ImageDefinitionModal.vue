<script setup lang="ts">
/**
 * Create or edit an image recipe: name, base image and packages up front,
 * environment and init script under Advanced. Saves only on submit.
 */
import { computed, ref, watch } from 'vue'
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
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import type { ImageDefinition, ImageDefinitionInput } from '@opencuria/client/types/images'
import ImageBaseDistroFields from './ImageBaseDistroFields.vue'
import ImageRecipeAdvanced from './ImageRecipeAdvanced.vue'
import {
  envVarsTextValid,
  formBaseDistro,
  imageDefinitionForm,
  imageDefinitionPayload,
  isBaseDistroSupported,
  isImageDefinitionFormValid,
  recipeFieldHints,
  type ImageDefinitionForm,
} from '@opencuria/chat-core/imageDefinitionLifecycle'

const props = withDefaults(
  defineProps<{
    open: boolean
    imageDefinition?: ImageDefinition | null
    saving?: boolean
    error?: string | null
  }>(),
  {
    imageDefinition: null,
    saving: false,
    error: null,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: [payload: ImageDefinitionInput]
}>()

const form = ref<ImageDefinitionForm>(imageDefinitionForm())
const advancedOpen = ref(false)

const isValid = computed(() => isImageDefinitionFormValid(form.value))
/** Package and script placeholders in the terms of the selected OS. */
const hints = computed(() => recipeFieldHints(formBaseDistro(form.value)))
const envValid = computed(() => envVarsTextValid(form.value.envVars))
const customDistroInvalid = computed(
  () =>
    form.value.baseDistroPreset === 'custom' &&
    form.value.customBaseDistro.trim() !== '' &&
    !isBaseDistroSupported(formBaseDistro(form.value)),
)

watch(
  () => props.open,
  (open) => {
    if (!open) return
    form.value = imageDefinitionForm(props.imageDefinition)
    // Never hide settings a recipe already uses.
    advancedOpen.value = Boolean(form.value.envVars || form.value.customInitScript)
  },
  { immediate: true },
)

function handleSave(): void {
  if (isValid.value && !props.saving) emit('saved', imageDefinitionPayload(form.value))
}

function setOpen(value: boolean): void {
  if (!props.saving) emit('update:open', value)
}
</script>

<template>
  <Dialog :open="open" @update:open="setOpen">
    <DialogContent class="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>{{
          imageDefinition ? 'Edit Image Definition' : 'New Image Definition'
        }}</DialogTitle>
        <DialogDescription class="sr-only">
          Name, base image and packages of the image recipe.
        </DialogDescription>
      </DialogHeader>

      <DialogBody>
        <p v-if="error" class="mb-4 text-sm text-destructive" role="alert">{{ error }}</p>
        <form id="image-definition-form" @submit.prevent="handleSave">
          <fieldset :disabled="saving" class="min-w-0 space-y-4">
            <div class="space-y-1.5">
              <Label for="image-definition-name">Name</Label>
              <Input id="image-definition-name" v-model="form.name" placeholder="Python dev" />
            </div>

            <div class="space-y-1.5">
              <Label for="image-definition-description">Description</Label>
              <Input
                id="image-definition-description"
                v-model="form.description"
                placeholder="Optional"
              />
            </div>

            <ImageBaseDistroFields
              v-model:preset="form.baseDistroPreset"
              v-model:custom="form.customBaseDistro"
              :custom-invalid="customDistroInvalid"
            />

            <div class="space-y-1.5">
              <Label for="image-definition-packages">Packages</Label>
              <Input
                id="image-definition-packages"
                v-model="form.packages"
                :placeholder="hints.packages"
              />
            </div>

            <ImageRecipeAdvanced
              v-model:open="advancedOpen"
              v-model:env-vars="form.envVars"
              v-model:init-script="form.customInitScript"
              :env-valid="envValid"
              :init-script-hint="hints.initScript"
            />
          </fieldset>
        </form>
      </DialogBody>

      <DialogFooter>
        <Button variant="outline" type="button" :disabled="saving" @click="setOpen(false)">
          Cancel
        </Button>
        <Button type="submit" form="image-definition-form" :disabled="saving || !isValid">
          {{ saving ? 'Saving…' : imageDefinition ? 'Save' : 'Create' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
