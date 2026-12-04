import React from "react";
import { HStack, Image, Text } from "@expo/ui/swift-ui";
import { font, foregroundStyle, lineLimit } from "@expo/ui/swift-ui/modifiers";
import type { NativeSymbol } from "./controls.types";
import { useTheme } from "./theme";

/**
 * Label of a prominent button tinted with the ink. SwiftUI draws white on the
 * tint, which vanishes on the near-white ink of dark mode, so an enabled label
 * takes `primaryForeground`; a disabled one keeps the system's dimmed color.
 */
export function ProminentLabel({
  title,
  symbol,
  enabled = true,
}: {
  title: string;
  symbol?: NativeSymbol | undefined;
  enabled?: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  const color = enabled ? [foregroundStyle(theme.primaryForeground)] : [];
  return (
    <HStack spacing={6}>
      {symbol ? (
        <Image
          systemName={symbol}
          modifiers={[
            font({ textStyle: "body", weight: "semibold" }),
            ...color,
          ]}
        />
      ) : null}
      <Text
        modifiers={[
          font({ textStyle: "body", weight: "semibold" }),
          lineLimit(1),
          ...color,
        ]}
      >
        {title}
      </Text>
    </HStack>
  );
}
