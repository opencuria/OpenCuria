/** A pending permission request with its allow and reject choices. */
import React from "react";
import { Platform, ScrollView, StyleSheet, Text, View } from "react-native";
import { ShieldAlert } from "lucide-react-native";
import type {
  HarnessPermissionRequest,
  HarnessPermissionResponse,
} from "@opencuria/chat-core/harness";
import { gateSourceLabel } from "@opencuria/chat-core/harnessSubtaskActivity";
import { Button } from "../../ui/controls";
import { useTheme } from "../../ui/theme";

import type { ComposerGates } from "./ComposerSheets.types";
import {
  SheetHeader,
  settle,
  sheetStyles,
  useRequestPage,
} from "./SheetHeader";

/** Who asks, the tool and its title, and the command pattern if any. */
function PermissionBody({
  request,
}: {
  request: HarnessPermissionRequest;
}): React.JSX.Element {
  const { theme } = useTheme();
  const source = gateSourceLabel(request.agent_name);
  return (
    <ScrollView
      style={styles.shrink}
      contentContainerStyle={styles.body}
      nestedScrollEnabled
      scrollsToTop={false}
    >
      <Text style={[styles.hint, { color: theme.mutedText }]}>
        {source
          ? `The ${source} wants to run a tool that needs approval.`
          : "The agent wants to run a tool that needs approval."}
      </Text>
      <View style={styles.permissionTitle}>
        <Text
          style={[
            styles.tool,
            { color: theme.text, backgroundColor: theme.surfaceMuted },
          ]}
        >
          {request.tool}
        </Text>
        <Text
          style={[
            sheetStyles.questionText,
            styles.spacer,
            { color: theme.text },
          ]}
        >
          {request.title}
        </Text>
      </View>
      {request.pattern ? (
        <View style={[styles.code, { backgroundColor: theme.codeBackground }]}>
          <Text selectable style={[styles.codeText, { color: theme.text }]}>
            {request.pattern}
          </Text>
        </View>
      ) : null}
    </ScrollView>
  );
}

/** Reject, Approve once and, on its own, Always allow. */
function PermissionActions({
  resolving,
  resolve,
}: {
  resolving: boolean;
  resolve: (response: HarnessPermissionResponse) => void;
}): React.JSX.Element {
  return (
    <>
      <View style={sheetStyles.actions}>
        <Button
          title="Reject"
          shape="capsule"
          variant="outline"
          disabled={resolving}
          onPress={() => {
            resolve("reject");
          }}
          style={sheetStyles.action}
        />
        <Button
          title="Approve once"
          shape="capsule"
          variant="secondary"
          disabled={resolving}
          onPress={() => {
            resolve("once");
          }}
          style={sheetStyles.action}
        />
      </View>
      <View style={sheetStyles.actions}>
        <Button
          title="Always allow"
          shape="capsule"
          variant="primary"
          busy={resolving}
          onPress={() => {
            resolve("always");
          }}
          style={sheetStyles.action}
        />
      </View>
    </>
  );
}

export function PermissionSheet({
  requests,
  resolving,
  onResolve,
  collapsed,
  onToggleCollapsed,
}: {
  requests: HarnessPermissionRequest[];
  resolving: boolean;
  onResolve: ComposerGates["onResolvePermission"];
  collapsed: boolean;
  onToggleCollapsed: () => void;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const { page, setPage, request } = useRequestPage(requests);
  if (!request) return null;
  const resolve = (response: HarnessPermissionResponse) => {
    if (!resolving) void settle(() => onResolve(request.request_id, response));
  };
  return (
    <View testID="composer-permission-sheet" style={styles.shrink}>
      <SheetHeader
        icon={<ShieldAlert size={16} color={theme.warning} />}
        title="Permission required"
        noun="permission"
        page={page}
        total={requests.length}
        onPage={setPage}
        busy={resolving}
        collapsed={collapsed}
        onToggleCollapsed={onToggleCollapsed}
      />
      {collapsed ? null : (
        <>
          <PermissionBody request={request} />
          <PermissionActions resolving={resolving} resolve={resolve} />
        </>
      )}
    </View>
  );
}

const MONOSPACE = Platform.select({ ios: "Menlo", default: "monospace" });

const styles = StyleSheet.create({
  shrink: { flexShrink: 1, minHeight: 0 },
  spacer: { flex: 1 },
  body: { gap: 18, paddingHorizontal: 16, paddingTop: 2, paddingBottom: 10 },
  hint: { fontSize: 13, lineHeight: 18 },
  permissionTitle: { flexDirection: "row", alignItems: "center", gap: 8 },
  tool: {
    borderRadius: 8,
    paddingHorizontal: 7,
    paddingVertical: 2,
    fontFamily: MONOSPACE,
    fontSize: 12,
    overflow: "hidden",
  },
  code: { borderRadius: 12, borderCurve: "continuous", padding: 12 },
  codeText: { fontFamily: MONOSPACE, fontSize: 12, lineHeight: 18 },
});
