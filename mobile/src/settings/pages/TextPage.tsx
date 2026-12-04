import React from "react";
import { Share } from "react-native";
import * as Clipboard from "expo-clipboard";
import type { ModalPrimaryAction } from "../../ui/ModalFrame.types";
import type {
  NativeFormRow,
  NativeFormSection,
  NativeFormTone,
} from "../../ui/NativeForm.types";
import { loadErrorState } from "../../ui/formStates";
import { showToast } from "../../ui/toast";
import { SettingsPage } from "../SettingsPage";

export interface TextPageProps {
  title: string;
  /** Label above the text, e.g. "Public key". */
  label: string;
  text: string | undefined;
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  /** What failed to load, e.g. "build log"; defaults to the label. */
  things?: string;
  /** Code-like text in a monospaced font (default). */
  monospace?: boolean;
  /** Shown above the text, e.g. a one-time secret warning. */
  notice?: string | undefined;
  noticeTone?: NativeFormTone;
  footer?: string | undefined;
  /** Shown when the text is empty. */
  emptyText?: string;
  copyTitle?: string;
  primaryAction?: ModalPrimaryAction;
  testID?: string;
}

function noticeSections(
  notice: string | undefined,
  tone: NativeFormTone,
): NativeFormSection[] {
  if (!notice) return [];
  return [
    {
      id: "notice",
      rows: [{ kind: "note", id: "notice", text: notice, tone }],
    },
  ];
}

/** Copy and Share for a text that is there. */
function textActions(text: string, copyTitle: string): NativeFormRow[] {
  if (!text) return [];
  return [
    {
      kind: "button",
      id: "copy",
      title: copyTitle,
      symbol: "doc.on.doc",
      onPress: () => {
        void Clipboard.setStringAsync(text);
        showToast({ title: "Copied", tone: "success" });
      },
    },
    {
      kind: "button",
      id: "share",
      title: "Share",
      symbol: "square.and.arrow.up",
      onPress: () => void Share.share({ message: text }).catch(() => undefined),
    },
  ];
}

function textSections(
  text: string,
  props: TextPageProps & typeof DEFAULTS,
): NativeFormSection[] {
  const { label, monospace } = props;
  return [
    ...noticeSections(props.notice, props.noticeTone),
    {
      id: "text",
      footer: props.footer,
      rows: [
        {
          kind: "value",
          id: "text",
          testID: "text-value",
          label,
          value: text || props.emptyText,
          monospace,
          stacked: !monospace,
        },
        ...textActions(text, props.copyTitle),
      ],
    },
  ];
}

const DEFAULTS = {
  monospace: true,
  noticeTone: "warning" as NativeFormTone,
  emptyText: "Nothing to show.",
  copyTitle: "Copy",
};

/** Read-only text such as a public key, token or build log, with Copy and Share. */
export function TextPage(props: TextPageProps): React.JSX.Element {
  const { text, error, onRetry } = props;
  const options = { ...DEFAULTS, ...props };
  const sections = text === undefined ? [] : textSections(text, options);
  const failure =
    error && text === undefined
      ? loadErrorState(props.things ?? props.label.toLowerCase(), error, () =>
          onRetry?.(),
        )
      : undefined;
  return (
    <SettingsPage
      title={props.title}
      sections={failure ? [] : sections}
      empty={failure}
      loading={Boolean(props.loading) && text === undefined && !failure}
      primaryAction={props.primaryAction}
      testID={props.testID}
    />
  );
}
