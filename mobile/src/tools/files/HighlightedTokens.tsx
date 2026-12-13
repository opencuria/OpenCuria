import React from "react";
import { Text, type TextStyle } from "react-native";
import type { HighlightedToken } from "./highlights";

/** Bit flags of a token's `fontStyle`. */
const ITALIC = 1;
const BOLD = 2;

function tokenStyle(token: HighlightedToken, color: string): TextStyle {
  const flags = token.fontStyle ?? 0;
  return {
    color: token.color ?? color,
    fontWeight: (flags & BOLD) === BOLD ? "700" : "400",
    fontStyle: (flags & ITALIC) === ITALIC ? "italic" : "normal",
  };
}

/**
 * One styled Text per highlighted token of a line, or null without tokens
 * (callers then show the plain line).
 */
export function highlightedTokens(
  tokens: readonly HighlightedToken[] | undefined,
  color: string,
  show: (content: string) => string,
): React.ReactNode[] | null {
  if (!tokens?.length) return null;
  return tokens.map((token, index) => (
    <Text key={index} style={tokenStyle(token, color)}>
      {show(token.content)}
    </Text>
  ));
}
