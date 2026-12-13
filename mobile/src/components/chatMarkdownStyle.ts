/** The native Markdown style of chat text, per theme and variant. */
import type { OpenCuriaTheme } from "../ui/theme";

export type ChatMarkdownVariant = "body" | "prompt" | "quiet";

const SEMIBOLD = "600" as const;

function headingStyles(theme: OpenCuriaTheme) {
  const heading = (
    fontSize: number,
    lineHeight: number,
    margins: { marginTop: number; marginBottom: number } | null,
  ) => ({
    color: theme.text,
    fontSize,
    lineHeight,
    fontWeight: SEMIBOLD,
    ...margins,
  });
  return {
    h1: heading(26, 32, { marginTop: 20, marginBottom: 8 }),
    h2: heading(22, 29, { marginTop: 18, marginBottom: 7 }),
    h3: heading(19, 27, { marginTop: 16, marginBottom: 6 }),
    h4: heading(17, 24, null),
    h5: { color: theme.text, fontSize: 16, fontWeight: SEMIBOLD },
    h6: { color: theme.text, fontSize: 15, fontWeight: SEMIBOLD },
  };
}

/** Inline marks keep the text's ink; links differ only by their underline. */
function inlineStyles(theme: OpenCuriaTheme, ink: string) {
  return {
    strong: { color: ink },
    em: { color: ink },
    strikethrough: { color: ink },
    underline: { color: ink },
    link: { color: ink, underline: true },
    code: {
      color: ink,
      backgroundColor: theme.codeBackground,
      borderColor: theme.border,
    },
    inlineImage: { size: 20 },
    inlineMath: { color: ink },
  };
}

function blockStyles(theme: OpenCuriaTheme, ink: string, quiet: boolean) {
  return {
    taskList: {
      checkedColor: theme.mutedText,
      borderColor: theme.border,
      checkmarkColor: theme.background,
    },
    codeBlock: {
      color: theme.text,
      backgroundColor: theme.codeBackground,
      borderColor: theme.border,
      borderWidth: 1,
      borderRadius: 14,
      padding: 14,
      fontSize: 13,
      marginBottom: 12,
    },
    blockquote: {
      color: theme.mutedText,
      borderColor: theme.border,
      backgroundColor: theme.background,
      borderWidth: 2,
      borderRadius: 12,
      padding: 12,
      marginBottom: 10,
    },
    list: {
      color: ink,
      bulletColor: ink,
      markerColor: ink,
      gapWidth: 8,
      marginLeft: 18,
      itemSpacing: quiet ? 4 : 8,
    },
    math: {
      color: theme.text,
      backgroundColor: theme.codeBackground,
      fontSize: 16,
    },
  };
}

function tableStyles(theme: OpenCuriaTheme) {
  return {
    table: {
      color: theme.text,
      headerBackgroundColor: theme.background,
      headerTextColor: theme.text,
      rowEvenBackgroundColor: theme.background,
      rowOddBackgroundColor: theme.background,
      borderColor: theme.border,
      borderWidth: 1,
      borderRadius: 0,
      cellPaddingHorizontal: 12,
      cellPaddingVertical: 12,
    },
    image: {
      borderRadius: 14,
      maxHeight: 320,
      resizeMode: "contain" as const,
      marginBottom: 10,
    },
    thematicBreak: {
      color: theme.border,
      height: 1,
      marginTop: 10,
      marginBottom: 10,
    },
  };
}

function paragraphMargin(variant: ChatMarkdownVariant): number {
  if (variant === "prompt") return 0;
  return variant === "quiet" ? 10 : 14;
}

/**
 * The style of one variant: `quiet` is smaller, muted text for tool and
 * reasoning details; a prompt has no paragraph margin below.
 */
export function chatMarkdownStyle(
  theme: OpenCuriaTheme,
  variant: ChatMarkdownVariant,
) {
  const quiet = variant === "quiet";
  // The transcript stays uncolored: links and quotes only differ in shape.
  const ink = quiet ? theme.mutedText : theme.text;
  return {
    paragraph: {
      color: ink,
      fontSize: quiet ? 15 : 17,
      lineHeight: quiet ? 22 : 26,
      marginTop: 0,
      marginBottom: paragraphMargin(variant),
    },
    ...headingStyles(theme),
    ...inlineStyles(theme, ink),
    ...blockStyles(theme, ink, quiet),
    ...tableStyles(theme),
  };
}
