import React from "react";
import { Alert } from "react-native";
import { render, renderHook } from "@testing-library/react-native";
import type { AuthUser, Organization } from "@opencuria/client/types/account";
import type { Credential } from "@opencuria/client/types/credentials";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import type {
  CreateClientOptions,
  OpenCuriaClient,
} from "@opencuria/client/client";
import { buildClient } from "@opencuria/client/client.fixtures";
import { actAsync } from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";
import { ResourceStore } from "./resources";
import {
  SettingsEnvironmentContext,
  SettingsNavigationContext,
  type SettingsChoice,
  type SettingsEnvironment,
  type SettingsNavigation,
} from "./SettingsContext";
import { buildCredential } from "@opencuria/client/types/credentials.fixtures";

/** Test helpers for settings pages; not part of the app bundle. */
export const testOrganization: Organization = {
  id: "org-1",
  name: "Acme",
  slug: "acme",
  role: "admin",
  created_at: "2026-01-01T00:00:00Z",
};

export const testUser: AuthUser = {
  id: 7,
  email: "ada@example.com",
  first_name: "Ada",
  last_name: "Lovelace",
  is_instance_admin: false,
  has_password: true,
  organizations: [testOrganization],
};

/**
 * A client whose given (mocked) methods answer; any other request fails. A
 * test that mocks `createClient` passes the real one as `create`.
 */
export function mockClient(
  overrides: Parameters<typeof buildClient>[0],
  create?: (options: CreateClientOptions) => OpenCuriaClient,
): OpenCuriaClient {
  return buildClient(overrides, create);
}

/** The callbacks the main screen gives Settings, as mocks. */
export function testSettingsCallbacks() {
  return {
    refreshWorkspaces: jest.fn(() => Promise.resolve()),
    onCatalogChanged: jest.fn(),
    onOpenWorkspace: jest.fn(),
    selectOrganization: jest.fn(),
    createOrganization: jest.fn(() => Promise.resolve()),
    updateProfile: jest.fn(() => Promise.resolve()),
    changePassword: jest.fn(() => Promise.resolve()),
    signOut: jest.fn(),
    signOutEverywhere: jest.fn(() => Promise.resolve()),
  };
}

export interface RenderSettingsOptions {
  client: OpenCuriaClient;
  admin?: boolean;
  environment?: Partial<SettingsEnvironment>;
}

/** A recorded navigation, an environment and a wrapper providing both. */
function settingsHarness({
  client,
  admin = true,
  environment = {},
}: RenderSettingsOptions) {
  const organization = {
    ...testOrganization,
    role: admin ? "admin" : "member",
  };
  const navigation: jest.Mocked<SettingsNavigation> = {
    push: jest.fn(),
    pop: jest.fn(),
    replace: jest.fn(),
    popToRoot: jest.fn(),
    close: jest.fn(),
    choose: jest.fn(),
    present: jest.fn(),
  };
  const value: SettingsEnvironment = {
    client,
    user: { ...testUser, organizations: [organization] },
    organizations: [organization],
    organizationId: organization.id,
    organization,
    isAdmin: admin,
    isInstanceAdmin: false,
    serverUrl: "https://curia.example",
    offline: false,
    resources: new ResourceStore(),
    workspaces: [],
    ...testSettingsCallbacks(),
    ...environment,
  };
  function SettingsWrapper({ children }: { children: React.ReactNode }) {
    return (
      <ThemeProvider>
        <SettingsEnvironmentContext.Provider value={value}>
          <SettingsNavigationContext.Provider value={navigation}>
            {children}
          </SettingsNavigationContext.Provider>
        </SettingsEnvironmentContext.Provider>
      </ThemeProvider>
    );
  }
  return { navigation, environment: value, wrapper: SettingsWrapper };
}

/** Renders one settings page with a recorded navigation and environment. */
export function renderSettingsPage(
  page: React.ReactElement,
  options: RenderSettingsOptions,
) {
  const { wrapper, ...harness } = settingsHarness(options);
  return { ...render(page, { wrapper }), ...harness };
}

/** Renders a settings hook in the environment `renderSettingsPage` gives pages. */
export function renderSettingsHook<Result, Props>(
  hook: (props: Props) => Result,
  options: RenderSettingsOptions & { initialProps?: Props },
) {
  const { wrapper, ...harness } = settingsHarness(options);
  return {
    ...renderHook(hook, {
      wrapper,
      ...(options.initialProps === undefined
        ? {}
        : { initialProps: options.initialProps }),
    }),
    ...harness,
  };
}

/** The choice page a settings page pushed `index`-th. */
export function pushedChoice(
  navigation: jest.Mocked<SettingsNavigation>,
  index = 0,
): SettingsChoice {
  const choice = navigation.choose.mock.calls[index]?.[0];
  if (!choice) throw new Error(`No choice page number ${String(index)}.`);
  return choice;
}

/** Spies on the next Alert and presses its button `button` on demand. */
export function confirmAlert(button: string) {
  const alert = jest.spyOn(Alert, "alert");
  return {
    async press() {
      const buttons = alert.mock.lastCall?.[2] ?? [];
      const { onPress } = buttons.find((entry) => entry.text === button) ?? {};
      if (!onPress) throw new Error(`The last alert has no "${button}".`);
      await actAsync(() => {
        onPress();
      });
      alert.mockRestore();
    },
  };
}

/** A credential service; GitHub tokens unless overridden. */
export const testService = (
  overrides: Partial<CredentialService>,
): CredentialService => ({
  id: "svc-env",
  name: "GitHub",
  slug: "github",
  description: "",
  credential_type: "env",
  organization_id: null,
  env_var_name: "GITHUB_TOKEN",
  target_path: "",
  label: "",
  oauth_server_url: "",
  is_active: true,
  ...overrides,
});

/** A personal GitHub token credential of the test user unless overridden. */
export const testCredential = (overrides: Partial<Credential>): Credential =>
  buildCredential({
    id: "cred-1",
    name: "GitHub token",
    service_id: "svc-env",
    service_name: "GitHub",
    service_slug: "github",
    created_by_id: testUser.id,
    env_var_name: "GITHUB_TOKEN",
    created_at: "2026-10-01T00:00:00Z",
    ...overrides,
  });
