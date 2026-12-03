/**
 * Template stand-ins for the scheduled task dialog's composer and the shadcn
 * parts it uses: tabs and selects work through provide/inject, dialogs render
 * in place with a button that simulates an outside click.
 */
import { inject, provide } from 'vue'
import type { SetupContext } from 'vue'

const passthrough = { template: '<div><slot /></div>' }
const tabsModelKey = Symbol('tabs-model')
const selectUpdateKey = Symbol('select-update')

interface TabsModel {
  props: { modelValue?: string | undefined }
  select(value: string): void
}

/** The composer reduced to the task prompt, its error and the run lock. */
const composerStub = {
  name: 'HarnessChatInput',
  props: ['task', 'selection', 'session', 'run', 'skillOptions'],
  emits: [
    'update:prompt',
    'update:skillIds',
    'update:model',
    'update:effort',
    'update:mode',
    'update:harnessId',
    'uploading',
  ],
  template: `
    <div>
      <textarea
        data-testid="task-prompt"
        :value="task?.prompt ?? ''"
        :disabled="run?.disabled"
        @input="$emit('update:prompt', $event.target.value)"
      />
      <p v-if="task?.promptError" data-testid="task-prompt-error">{{ task.promptError }}</p>
    </div>
  `,
}

const tabsStub = {
  props: { modelValue: String },
  emits: ['update:modelValue'],
  setup(props: TabsModel['props'], { emit }: SetupContext<['update:modelValue']>) {
    provide<TabsModel>(tabsModelKey, {
      props,
      select: (value) => {
        emit('update:modelValue', value)
      },
    })
  },
  template: '<div><slot /></div>',
}

const tabsContentStub = {
  props: { value: String },
  setup() {
    return { tabs: inject<TabsModel>(tabsModelKey) }
  },
  template: '<div v-if="value === tabs?.props.modelValue" :data-tab-content="value"><slot /></div>',
}

const tabsTriggerStub = {
  props: { value: String },
  setup() {
    return { tabs: inject<TabsModel>(tabsModelKey) }
  },
  template: '<button type="button" @click="value && tabs?.select(value)"><slot /></button>',
}

const selectStub = {
  props: { modelValue: String, disabled: Boolean },
  emits: ['update:modelValue'],
  setup(_props: unknown, { emit }: SetupContext<['update:modelValue']>) {
    provide(selectUpdateKey, (value: string) => {
      emit('update:modelValue', value)
    })
  },
  template: `<div :aria-disabled="disabled ? 'true' : undefined"><slot /></div>`,
}

const selectItemStub = {
  props: { value: String },
  setup() {
    return { update: inject<(value: string) => void>(selectUpdateKey) }
  },
  template: '<button type="button" @click="value && update?.(value)"><slot /></button>',
}

export const scheduledTaskDialogStubs = {
  ModelPicker: true,
  HarnessChatInput: composerStub,
  DropdownMenu: passthrough,
  DropdownMenuTrigger: passthrough,
  DropdownMenuContent: passthrough,
  DropdownMenuItem: {
    emits: ['select'],
    template: `<button type="button" @click.prevent="$emit('select', $event)"><slot /></button>`,
  },
  Dialog: {
    props: { open: Boolean },
    emits: ['update:open'],
    template: `
      <div v-if="open">
        <button
          type="button"
          data-testid="simulate-dialog-outside-click"
          @click="$emit('update:open', false)"
        />
        <slot />
      </div>
    `,
  },
  DialogContent: passthrough,
  DialogDescription: passthrough,
  DialogFooter: passthrough,
  DialogHeader: passthrough,
  DialogTitle: passthrough,
  Tabs: tabsStub,
  TabsContent: tabsContentStub,
  TabsList: passthrough,
  TabsTrigger: tabsTriggerStub,
  Select: selectStub,
  SelectTrigger: { template: '<button type="button"><slot /></button>' },
  SelectValue: { template: '<span>Select a workspace…</span>' },
  SelectContent: passthrough,
  SelectItem: selectItemStub,
}
