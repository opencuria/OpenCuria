import React from "react";
import { StyleSheet, Text, View } from "react-native";
import { Image } from "expo-image";
import { LayoutGrid } from "lucide-react-native";
import type { PublishedAppReference } from "@opencuria/chat-core/publishedApps";
import { Button } from "../ui/controls";
import { useTheme } from "../ui/theme";
import {
  appActionTitle,
  appSubtitle,
  downloadLabel,
  type AppRow,
} from "./appPresentation";
import { runPrimaryAction, type AppsState } from "./useApps";

/** The line under the name: the row's subtitle, else what is known. */
function cardSubtitle(
  reference: PublishedAppReference,
  apps: AppsState,
  row: AppRow | undefined,
): string {
  const progress = apps.progress[reference.appId];
  if (row) return appSubtitle(row, apps.platform, progress);
  if (progress !== undefined) return downloadLabel(progress);
  if (apps.loaded) return "No longer available";
  return reference.versionName ? `Version ${reference.versionName}` : "";
}

function AppTile({ icon }: { icon: string | undefined }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={[styles.tile, { backgroundColor: theme.controlFill }]}>
      {icon ? (
        <Image
          source={{ uri: icon }}
          style={styles.icon}
          accessibilityIgnoresInvertColors
        />
      ) : (
        <LayoutGrid size={22} color={theme.text} />
      )}
    </View>
  );
}

/**
 * An app the agent sent to the phone, in the transcript: its name and
 * version with the one action that fits (install, update or open).
 */
export function PublishedAppCard({
  reference,
  apps,
}: {
  reference: PublishedAppReference;
  apps: AppsState;
}): React.JSX.Element {
  const { theme } = useTheme();
  const row = apps.rows.find((item) => item.appId === reference.appId);
  const action = row && apps.supported ? appActionTitle(row.state) : null;
  const subtitle = cardSubtitle(reference, apps, row);
  return (
    <View
      testID={`published-app-${reference.appId}`}
      style={[styles.card, { backgroundColor: theme.card }]}
    >
      <AppTile icon={apps.icons[reference.appId]} />
      <View style={styles.text}>
        <Text numberOfLines={1} style={[styles.name, { color: theme.text }]}>
          {row?.name ?? reference.name}
        </Text>
        {subtitle ? (
          <Text
            numberOfLines={2}
            style={[styles.subtitle, { color: theme.mutedText }]}
          >
            {subtitle}
          </Text>
        ) : null}
      </View>
      {action && row ? (
        <Button
          title={action}
          variant={action === "Open" ? "secondary" : "primary"}
          compact
          shape="capsule"
          busy={apps.progress[reference.appId] !== undefined}
          // Sized to its label beside the name (see hugsContent).
          style={{ alignSelf: "center" }}
          onPress={() => void runPrimaryAction(apps, row)}
          accessibilityLabel={`${action} ${row.name}`}
          testID={`published-app-action-${reference.appId}`}
        />
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    borderRadius: 18,
    padding: 12,
  },
  tile: {
    width: 44,
    height: 44,
    borderRadius: 11,
    alignItems: "center",
    justifyContent: "center",
    overflow: "hidden",
  },
  icon: { width: 44, height: 44 },
  text: { flex: 1, gap: 2 },
  name: { fontSize: 15, fontWeight: "600" },
  subtitle: { fontSize: 13, lineHeight: 18 },
});
