import { HStack, Image, Link, Spacer, Text, VStack } from "@expo/ui/swift-ui";
import {
  font,
  foregroundStyle,
  lineLimit,
  padding,
  widgetURL,
} from "@expo/ui/swift-ui/modifiers";
import { createLiveActivity, type LiveActivityEnvironment } from "expo-widgets";
import type { ComponentProps } from "react";
import type {
  AgentActivityRow,
  AgentActivitySnapshot,
} from "@opencuria/client/types/account";

type SystemName = NonNullable<ComponentProps<typeof Image>["systemName"]>;

/**
 * The device's one Live Activity: running and waiting runs, then runs checked
 * off in the last 30 minutes, each opening its chat. Pure SwiftUI layout,
 * compiled into Expo's widget extension, where only its arguments and the
 * imported components exist: every helper lives inside.
 */
function layout(
  props: AgentActivitySnapshot,
  environment: LiveActivityEnvironment,
) {
  "widget";
  const rows = props.activities ?? [];
  const active = props.activeCount;
  const done = props.finishedCount ?? 0;
  // Pushed updates the device cannot decrypt arrive as empty props.
  const stale = environment.isStale || typeof active !== "number";
  const attention = rows.find(
    (row) =>
      row.phase === "waiting_for_approval" || row.phase === "waiting_for_input",
  );
  const muted = "#A3A3AD";
  // No destructuring: older Babel profiles turn it into helpers the widget
  // extension lacks (AgentActivity.test.tsx checks the compiled layout).
  const symbols: Record<string, { glyph: SystemName; color: string }> = {
    running: { glyph: "circle.dashed", color: "#A3B6FF" },
    waiting_for_approval: {
      glyph: "exclamationmark.circle.fill",
      color: "#FBBF24",
    },
    waiting_for_input: {
      glyph: "exclamationmark.circle.fill",
      color: "#FBBF24",
    },
    completed: { glyph: "checkmark.circle.fill", color: "#4ADE80" },
    error: { glyph: "xmark.circle.fill", color: "#F87171" },
    interrupted: { glyph: "stop.circle.fill", color: muted },
  };
  const symbol = (phase?: string) => symbols[phase ?? ""] ?? symbols.running;
  const outcomes: Record<string, string> = {
    completed: "Agent finished",
    error: "Agent run failed",
    interrupted: "Agent stopped",
  };
  const agents = (count: number) =>
    count === 1 ? "1 agent" : `${String(count)} agents`;
  const working = attention
    ? "Needs your attention"
    : `${agents(active)} working`;
  const label = stale
    ? "Status out of date"
    : active > 0
      ? done > 0
        ? `${working} · ${String(done)} done`
        : working
      : done > 1
        ? `${agents(done)} finished`
        : (outcomes[rows[0]?.phase ?? ""] ?? "No agents running");
  const look: { glyph: SystemName; color: string } = stale
    ? { glyph: "clock", color: muted }
    : symbol(attention?.phase ?? (active > 0 ? "running" : rows[0]?.phase));
  const glyph = look.glyph;
  const color = look.color;
  const link = (row?: AgentActivityRow) =>
    row
      ? `opencuria:///?deviceId=${props.deviceId}&organizationId=${props.organizationId}&workspaceId=${row.workspaceId}&sessionId=${row.sessionId}`
      : "opencuria:///";
  // Taps outside a row open the chat that needs attention, else the first.
  const opens = widgetURL(link(attention ?? rows[0]));

  const status = (
    <HStack spacing={8} modifiers={[opens]}>
      <Image systemName={glyph} size={18} color={color} />
      <Text
        modifiers={[
          font({ size: 14, weight: "semibold" }),
          foregroundStyle("#FFFFFF"),
          lineLimit(1),
        ]}
      >
        {label}
      </Text>
      <Spacer />
      <Text
        modifiers={[
          font({ size: 11, weight: "semibold" }),
          foregroundStyle(muted),
        ]}
      >
        OpenCuria
      </Text>
    </HStack>
  );

  const row = (item: AgentActivityRow) => {
    const phase = symbol(item.phase);
    return (
      <Link key={item.sessionId} destination={link(item)}>
        <HStack spacing={8}>
          <Image systemName={phase.glyph} size={13} color={phase.color} />
          <Text
            modifiers={[
              font({ size: 13, weight: "medium" }),
              // Checked-off runs step back behind the ones still going.
              foregroundStyle(item.finishedAt ? muted : "#F4F4F6"),
              lineLimit(1),
            ]}
          >
            {item.title}
          </Text>
          <Spacer />
          <Text
            modifiers={[
              font({ size: 11 }),
              foregroundStyle(muted),
              lineLimit(1),
            ]}
          >
            {item.workspaceName}
          </Text>
          {item.finishedAt ? (
            <Text
              date={new Date(item.finishedAt)}
              dateStyle="time"
              modifiers={[font({ size: 11 }), foregroundStyle(muted)]}
            />
          ) : null}
        </HStack>
      </Link>
    );
  };

  const list = (
    <VStack alignment="leading" spacing={6}>
      {rows.slice(0, 3).map(row)}
    </VStack>
  );

  return {
    banner: (
      <VStack
        alignment="leading"
        spacing={8}
        modifiers={[padding({ all: 16 }), opens]}
      >
        {status}
        {list}
      </VStack>
    ),
    compactLeading: (
      <Image systemName={glyph} size={18} color={color} modifiers={[opens]} />
    ),
    compactTrailing: (
      <Text
        modifiers={[
          font({ size: 13, weight: "semibold" }),
          foregroundStyle(color),
          opens,
        ]}
      >
        {stale ? "–" : `${String(active > 0 ? active : done)}`}
      </Text>
    ),
    minimal: (
      <Image systemName={glyph} size={16} color={color} modifiers={[opens]} />
    ),
    expandedCenter: status,
    expandedBottom: list,
  };
}

export const AgentActivity = createLiveActivity(
  "OpenCuriaAgentActivity",
  layout,
);
