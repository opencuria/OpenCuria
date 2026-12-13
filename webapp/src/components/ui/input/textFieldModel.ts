import { useVModel } from '@vueuse/core'
import { definedProps } from '@/lib/utils'

/** The value props of a text field: bound with v-model, or starting from a default. */
interface TextFieldValueProps {
  readonly defaultValue?: string | number | undefined
  readonly modelValue?: string | number | undefined
}

type TextFieldValueEmit = (e: 'update:modelValue', payload: string | number) => void

/** The value an Input or Textarea edits: a passive v-model that starts at `defaultValue`. */
export function useTextFieldModel(props: TextFieldValueProps, emit: TextFieldValueEmit) {
  return useVModel(props, 'modelValue', emit, {
    passive: true,
    ...definedProps({ defaultValue: props.defaultValue }),
  })
}
