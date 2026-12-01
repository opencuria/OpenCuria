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
