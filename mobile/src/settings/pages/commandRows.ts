import * as Clipboard from "expo-clipboard";
import type { NativeFormRow } from "../../ui/NativeForm.types";
import { showSuccess } from "../feedback";

/** A command to run on a host, with the button that copies it. */
export function commandRows(label: string, command: string): NativeFormRow[] {
  return [
    {
      kind: "value",
      id: "command",
      testID: "command",
      label,
      value: command,
      monospace: true,
    },
    {
      kind: "button",
      id: "copy-command",
      title: "Copy command",
      symbol: "doc.on.doc",
      onPress: () => {
        void Clipboard.setStringAsync(command);
        showSuccess("Copied");
      },
    },
  ];
}
