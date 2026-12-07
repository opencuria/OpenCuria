/** Inline stand-ins for shadcn overlay parts: they render their slot in place. */
const slot = { template: '<div><slot /></div>' }

export const dialogStubs = {
  Dialog: slot,
  DialogTrigger: slot,
  DialogContent: slot,
  DialogHeader: slot,
  DialogTitle: slot,
  DialogDescription: slot,
  DialogBody: slot,
  DialogFooter: slot,
}

export const dropdownMenuStubs = {
  DropdownMenu: slot,
  DropdownMenuTrigger: slot,
  DropdownMenuContent: slot,
  DropdownMenuLabel: slot,
  DropdownMenuSeparator: { template: '<hr />' },
  DropdownMenuSub: slot,
  DropdownMenuSubTrigger: slot,
  DropdownMenuSubContent: slot,
}

/** A menu item as a plain button: `disabled` and the click reach the test. */
export const menuItemStub = {
  inheritAttrs: false,
  props: { disabled: { type: Boolean, default: false } },
  emits: ['click'],
  template:
    '<button type="button" v-bind="$attrs" :disabled="disabled" @click="$emit(\'click\', $event)"><slot /></button>',
}

export const tooltipStubs = {
  TooltipProvider: slot,
  Tooltip: slot,
  TooltipTrigger: slot,
  TooltipContent: slot,
}

/** Selects as plain markup: the value and options are readable, `update:modelValue` is emitted by hand. */
export const selectStubs = {
  Select: {
    name: 'Select',
    props: ['modelValue', 'disabled'],
    emits: ['update:modelValue'],
    template:
      '<div class="select" :data-value="modelValue" :data-disabled="disabled"><slot /></div>',
  },
  SelectTrigger: slot,
  SelectValue: { template: '<span />' },
  SelectContent: slot,
  SelectSeparator: { template: '<hr />' },
  SelectItem: {
    props: ['value'],
    template: '<div class="option" :data-value="value"><slot /></div>',
  },
}
