import type { ModalPrimaryAction as Action } from "./ModalFrame.types";

/** iOS shows the primary action in the navigation bar (see `ModalFrame.ios`). */
export const ModalPrimaryAction: (props: { action: Action }) => null = () =>
  null;
