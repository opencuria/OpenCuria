import React, { useState } from "react";
import {
  TEST_LOGINS_FILE,
  testLoginEntries,
} from "@opencuria/chat-core/testLogins";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { NativeFormEmptyState } from "../ui/NativeForm.types";
import { ResourceStore, useResource } from "../settings/resources";
import { loadFailure, refreshError } from "../settings/sections";
import { SettingsPage } from "../settings/SettingsPage";
import { testLoginErrorSections, testLoginSections } from "./testLoginSections";

const NO_TEST_LOGINS: NativeFormEmptyState = {
  title: "No test logins",
  description: `Add test accounts of your app to ${TEST_LOGINS_FILE} in its repository.`,
  symbol: "person.badge.key",
};

/**
 * The test logins of the workspace's apps, pushed from the workspace sheet:
 * loaded when the page opens, with the entries their files skipped.
 */
export function TestLoginsPage({
  client,
  workspaceId,
}: {
  client: OpenCuriaClient;
  workspaceId: string;
}): React.JSX.Element {
  // Each opened page loads afresh: the files change with the repositories.
  const [store] = useState(() => new ResourceStore());
  const logins = useResource(store, "test-logins", () =>
    client.logins.workspace(workspaceId),
  );
  const files = logins.data?.files ?? [];
  const failure = logins.data ? undefined : loadFailure("test logins", logins);
  const sections = [
    ...refreshError("test-logins", logins),
    ...testLoginSections(testLoginEntries(files)),
    ...testLoginErrorSections(files),
  ];
  return (
    <SettingsPage
      title="Test logins"
      sections={failure ? [] : sections}
      loading={!logins.data && !logins.error}
      onRefresh={logins.reload}
      empty={failure ?? NO_TEST_LOGINS}
      testID="workspace-test-logins-page"
    />
  );
}
