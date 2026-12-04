/** Parts every composer sheet shares: the header with its pager, settling and styles. */
import React, { useEffect, useState } from "react";
import { StyleSheet, Text, View } from "react-native";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
} from "lucide-react-native";
import { IconButton } from "../../ui/controls";
import { useTheme } from "../../ui/theme";

/** Pages through requests of one kind; resets when the first request changes. */
export function usePage(firstId: string | undefined, total: number) {
  const [page, setPage] = useState(0);
  useEffect(() => {
    setPage(0);
  }, [firstId]);
  return [Math.min(page, Math.max(total - 1, 0)), setPage] as const;
}

export function SheetHeader({
  icon,
  title,
  badge,
  noun,
  page,
  total,
  onPage,
  busy,
  collapsed,
  onToggleCollapsed,
}: {
  icon: React.ReactNode;
  title: string;
  badge?: string | null;
  /** Singular noun for pager labels, e.g. "question". */
  noun: string;
  page: number;
  total: number;
  onPage: (page: number) => void;
  busy: boolean;
  collapsed: boolean;
  onToggleCollapsed: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.header}>
      {icon}
      <Text
        accessibilityRole="header"
        numberOfLines={1}
        style={[styles.title, { color: theme.text }]}
      >
        {title}
      </Text>
      {badge ? (
        <Text
          numberOfLines={1}
          style={[
            styles.badge,
            { color: theme.mutedText, borderColor: theme.border },
          ]}
        >
          {badge}
        </Text>
      ) : null}
      <View style={styles.spacer} />
      {total > 1 ? (
        <>
          <IconButton
            symbol="chevron.left"
            icon={<ChevronLeft size={18} color={theme.text} />}
            label={`Previous ${noun}`}
            size={40}
            disabled={busy || page === 0}
            onPress={() => {
              onPage(Math.max(0, page - 1));
            }}
            testID={`composer-${noun}-previous`}
          />
          <Text style={[styles.pageLabel, { color: theme.mutedText }]}>
            {page + 1} of {total}
          </Text>
          <IconButton
            symbol="chevron.right"
            icon={<ChevronRight size={18} color={theme.text} />}
            label={`Next ${noun}`}
            size={40}
            disabled={busy || page >= total - 1}
            onPress={() => {
              onPage(Math.min(total - 1, page + 1));
            }}
            testID={`composer-${noun}-next`}
          />
        </>
      ) : null}
      <IconButton
        symbol={collapsed ? "chevron.up" : "chevron.down"}
        icon={
          collapsed ? (
            <ChevronUp size={18} color={theme.mutedText} />
          ) : (
            <ChevronDown size={18} color={theme.mutedText} />
          )
        }
        label={
          collapsed
            ? `Show ${title.toLowerCase()}`
            : `Hide ${title.toLowerCase()}`
        }
        tone="quiet"
        size={40}
        onPress={onToggleCollapsed}
        testID={`composer-${noun}-collapse`}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  header: {
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingLeft: 16,
    paddingRight: 6,
  },
  title: { flexShrink: 1, fontSize: 15, fontWeight: "600" },
  badge: {
    flexShrink: 1,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: 8,
    paddingHorizontal: 6,
    paddingVertical: 1,
    fontSize: 12,
    overflow: "hidden",
  },
  spacer: { flex: 1 },
  pageLabel: { fontSize: 13, fontVariant: ["tabular-nums"] },
});

/** Runs a gate action; failures are shown by the host. */
export async function settle(
  action: () => void | Promise<void>,
): Promise<void> {
  try {
    await action();
  } catch {
    // Shown by the host, which owns the transport.
  }
}

export const sheetStyles = StyleSheet.create({
  questionText: { fontSize: 17, lineHeight: 22, fontWeight: "600" },
  actions: {
    flexDirection: "row",
    gap: 10,
    paddingHorizontal: 12,
    paddingTop: 12,
  },
  action: { flex: 1 },
});
