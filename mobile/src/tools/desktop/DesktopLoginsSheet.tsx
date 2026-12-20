import React, { useState } from "react";
import {
  TEST_LOGINS_NOTE,
  desktopFillNotice,
  testLoginEntries,
} from "@opencuria/chat-core/testLogins";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  DesktopLoginFill,
  DesktopLogins,
  DesktopWebsiteLogin,
} from "@opencuria/client/logins";
import type {
  NativeFormProps,
  NativeFormSection,
} from "../../ui/NativeForm.types";
import { NativeModal } from "../../ui/NativeModal";
import { showToast } from "../../ui/toast";
import { showFailure } from "../../settings/feedback";
import {
  ResourceStore,
  useResource,
  type Resource,
} from "../../settings/resources";
import { loadFailure, refreshError } from "../../settings/sections";
import {
  loginFillRow,
  testLoginErrorSections,
  testLoginSections,
  type TestLoginFill,
} from "../../workspaces/testLoginSections";

export interface DesktopLoginsSheetProps {
  client: OpenCuriaClient;
  workspaceId: string;
  /** This app's desktop viewer; it holds the input while a login fills. */
  viewerClientId: string;
  onClose: () => void;
}

type Login = Pick<DesktopLoginFill, "test_login" | "credential_id">;

/**
 * Fills one login at a time into the active tab, which showed `origin`. The
 * sheet closes once the server answered, so its notice shows above the
 * desktop.
 */
function useDesktopFill({
  client,
  workspaceId,
  viewerClientId,
  onClose,
}: DesktopLoginsSheetProps) {
  const [busy, setBusy] = useState<string | null>(null);
  const fill = async (origin: string, key: string, login: Login) => {
    if (busy !== null) return;
    setBusy(key);
    try {
      const { status } = await client.logins.fillDesktop(workspaceId, {
        viewer_client_id: viewerClientId,
        origin,
        ...login,
      });
      const notice = desktopFillNotice(status);
      onClose();
      showToast({
        title: notice.title,
        message: notice.detail,
        tone: notice.ok ? "success" : "warning",
      });
    } catch (cause) {
      showFailure("Not filled", cause);
    } finally {
      setBusy(null);
    }
  };
  return {
    busy,
    run: (origin: string, key: string, login: Login) =>
      void fill(origin, key, login),
  };
}

type Fill = ReturnType<typeof useDesktopFill>;

/** Website logins show their name and username and are only filled. */
function websiteSections(
  logins: readonly DesktopWebsiteLogin[],
  origin: string,
  fill: Fill,
): NativeFormSection[] {
  if (!logins.length) return [];
  return [
    {
      id: "website-logins",
      title: "Website logins",
      rows: logins.map((login) =>
        loginFillRow(
          {
            id: `website-login:${login.id}`,
            key: login.id,
            title: login.name,
            subtitle: login.username,
            testID: `website-login-fill:${login.id}`,
          },
          fill.busy,
          () => {
            fill.run(origin, login.id, { credential_id: login.id });
          },
        ),
      ),
    },
  ];
}

const NO_PAGE = {
  title: "No page open",
  description: "Open a page in the desktop browser first.",
  symbol: "globe",
} as const;

/** The page, its logins, skipped entries and what test logins fill. */
function loginSections(
  { origin, test_logins: files, website_logins: websites }: DesktopLogins,
  fill: Fill,
): Pick<NativeFormProps, "sections" | "empty"> {
  if (origin === null) return { sections: [], empty: NO_PAGE };
  const testFill: TestLoginFill = {
    busy: fill.busy,
    onFill: (entry) => {
      fill.run(origin, entry.key, { test_login: entry.login.name });
    },
  };
  const logins = [
    ...testLoginSections(testLoginEntries(files), {
      title: "Test logins",
      fill: testFill,
    }),
    ...websiteSections(websites, origin, fill),
  ];
  const errors = testLoginErrorSections(files);
  if (!logins.length && !errors.length)
    return {
      sections: [],
      empty: {
        title: "No logins for this page",
        description: `${origin}\n${TEST_LOGINS_NOTE}`,
        symbol: "person.badge.key",
      },
    };
  const page: NativeFormSection = {
    id: "page",
    rows: [{ kind: "value", id: "page-origin", label: "Page", value: origin }],
  };
  const note = { id: "note", rows: [], footer: TEST_LOGINS_NOTE };
  return { sections: [page, ...logins, ...errors, note] };
}

function loginsForm(
  logins: Resource<DesktopLogins>,
  fill: Fill,
): NativeFormProps {
  const { data } = logins;
  if (!data)
    return {
      sections: [],
      loading: !logins.error,
      empty: loadFailure("logins", logins),
    };
  const { sections, empty } = loginSections(data, fill);
  return {
    sections: [...refreshError("desktop-logins", logins), ...sections],
    empty,
  };
}

/**
 * The login menu of the desktop browser's active tab, loaded when it opens:
 * test logins of the workspace's apps (shown and copied) and website logins
 * (filled only). Filling never submits; the user signs in on the desktop.
 */
export function DesktopLoginsSheet(
  props: DesktopLoginsSheetProps,
): React.JSX.Element {
  const { client, workspaceId, onClose } = props;
  const [store] = useState(() => new ResourceStore());
  const logins = useResource(store, "desktop-logins", () =>
    client.logins.desktop(workspaceId),
  );
  const fill = useDesktopFill(props);
  return (
    <NativeModal
      visible
      onClose={onClose}
      title="Logins"
      testID="desktop-logins-sheet"
      form={{
        ...loginsForm(logins, fill),
        onRefresh: logins.reload,
        testID: "desktop-logins",
      }}
    />
  );
}
