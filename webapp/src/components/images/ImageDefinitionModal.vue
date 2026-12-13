<script setup lang="ts">
/**
 * Create or edit an image recipe: name, base image and packages up front,
 * environment and init script under Advanced. Saves only on submit.
 */
import { computed, ref, watch } from 'vue'
import FormDialog from '@/components/common/FormDialog.vue'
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
</script>

<template>
  <FormDialog
    :open="open"
    :title="imageDefinition ? 'Edit Image Definition' : 'New Image Definition'"
    description="Name, base image and packages of the image recipe."
    hide-description
    form-id="image-definition-form"
    :saving="saving"
    :can-submit="isValid"
    :submit-label="imageDefinition ? 'Save' : 'Create'"
    :error="error"
    content-class="sm:max-w-lg"
    @update:open="emit('update:open', $event)"
    @submit="handleSave"
  >
    <div class="space-y-1.5">
      <Label for="image-definition-name">Name</Label>
      <Input id="image-definition-name" v-model="form.name" placeholder="Python dev" />
    </div>

    <div class="space-y-1.5">
      <Label for="image-definition-description">Description</Label>
      <Input id="image-definition-description" v-model="form.description" placeholder="Optional" />
    </div>

    <ImageBaseDistroFields
      v-model:preset="form.baseDistroPreset"
      v-model:custom="form.customBaseDistro"
      :custom-invalid="customDistroInvalid"
    />

    <div class="space-y-1.5">
      <Label for="image-definition-packages">Packages</Label>
      <Input id="image-definition-packages" v-model="form.packages" :placeholder="hints.packages" />
    </div>

    <ImageRecipeAdvanced
      v-model:open="advancedOpen"
      v-model:env-vars="form.envVars"
      v-model:init-script="form.customInitScript"
      :env-valid="envValid"
      :init-script-hint="hints.initScript"
    />
  </FormDialog>
</template>
