/** Parts every composer sheet shares: the header with its pager, settling and styles. */
import React, { useCallback, useState } from "react";
import { StyleSheet, Text, View } from "react-native";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
} from "lucide-react-native";
import { IconButton } from "../../ui/controls";
import { useTheme } from "../../ui/theme";

/**
 * Pages through requests of one kind and returns the shown one; the pager
 * starts over when the first request changes.
 */
export function useRequestPage<T extends { request_id: string }>(
  requests: T[],
) {
  const firstId = requests[0]?.request_id;
  const [state, setState] = useState({ firstId, page: 0 });
  if (state.firstId !== firstId) setState({ firstId, page: 0 });
  const stored = state.firstId === firstId ? state.page : 0;
  const page = Math.min(stored, Math.max(requests.length - 1, 0));
  const setPage = useCallback((next: number) => {
    setState((current) => ({ ...current, page: next }));
  }, []);
  return { page, setPage, request: requests[page] };
}

/** "‹ 2 of 3 ›" for more than one request. */
function Pager({
  noun,
  page,
  total,
  onPage,
  busy,
}: {
  noun: string;
  page: number;
  total: number;
  onPage: (page: number) => void;
  busy: boolean;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (total <= 1) return null;
  return (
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
  );
}

/** Folds the sheet into its header, or unfolds it. */
function CollapseButton({
  title,
  noun,
  collapsed,
  onToggle,
}: {
  title: string;
  noun: string;
  collapsed: boolean;
  onToggle: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const Chevron = collapsed ? ChevronUp : ChevronDown;
  return (
    <IconButton
      symbol={collapsed ? "chevron.up" : "chevron.down"}
      icon={<Chevron size={18} color={theme.mutedText} />}
      label={`${collapsed ? "Show" : "Hide"} ${title.toLowerCase()}`}
      tone="quiet"
      size={40}
      onPress={onToggle}
      testID={`composer-${noun}-collapse`}
    />
  );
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
      <Pager
        noun={noun}
        page={page}
        total={total}
        onPage={onPage}
        busy={busy}
      />
      <CollapseButton
        title={title}
        noun={noun}
        collapsed={collapsed}
        onToggle={onToggleCollapsed}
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
