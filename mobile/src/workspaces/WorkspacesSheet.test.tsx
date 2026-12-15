import { Alert, type AlertButton } from "react-native";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { WorkspacesSheet } from "./WorkspacesSheet";
import { present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";
import { api, docs, mockClient, asClient } from "./workspaces.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

function renderSheet(
  client = mockClient(),
  workspaces = [api, docs],
  { loading = false, error = null as string | null } = {},
) {
  const onOpenWorkspace = jest.fn();
  const onRefresh = jest.fn().mockResolvedValue(undefined);
  const tree = render(
    <ThemeProvider>
      <WorkspacesSheet
        visible
        onClose={jest.fn()}
        client={asClient(client)}
        organizationId="org"
        workspaces={workspaces}
        loading={loading}
        error={error}
        activeWorkspaceId="ws-api"
        onOpenWorkspace={onOpenWorkspace}
        onRefresh={onRefresh}
      />
    </ThemeProvider>,
  );
  return { client, tree, onOpenWorkspace, onRefresh };
}

/** Press the button of the alert currently shown. */
function alertButton(
  alert: jest.SpyInstance<void, Parameters<typeof Alert.alert>>,
  text: string,
): AlertButton {
  const buttons = alert.mock.calls.at(-1)?.[2];
  return present(buttons?.find((button) => button.text === text));
}

afterEach(() => jest.restoreAllMocks());

it("lists workspaces by status, searches and opens a workspace's chats", async () => {
  const { onOpenWorkspace, tree } = renderSheet();
  // Group titles alone, without counts.
  const running = await screen.findByTestId("form-section-running");
  expect(within(running).getByText("Running")).toBeTruthy();
  expect(
    within(screen.getByTestId("form-section-stopped")).getAllByText("Stopped"),
  ).toHaveLength(2);
  const row = screen.getByRole("button", {
    name: /^api, Running · node-dev · v3/,
  });
  expect(row).toBeSelected();
  expect(within(row).getByText("Update")).toBeTruthy();

  fireEvent.changeText(screen.getByLabelText("Search workspaces"), "doc");
  expect(screen.queryByText("api")).toBeNull();
  fireEvent.press(screen.getByRole("button", { name: /^docs, Stopped/ }));
  expect(onOpenWorkspace).toHaveBeenCalledWith(docs);

  fireEvent.changeText(screen.getByLabelText("Search workspaces"), "zzz");
  expect(screen.getByText("No results")).toBeTruthy();
  expect(screen.getByText("Nothing matches “zzz”.")).toBeTruthy();
  expect(screen.queryByTestId("empty-new-workspace")).toBeNull();
  tree.unmount();
});

it("offers a retry when workspaces could not load", async () => {
  const { onRefresh, tree } = renderSheet(mockClient(), [], {
    error: "Network request failed",
  });
  expect(screen.getByText("Couldn’t load workspaces")).toBeTruthy();
  expect(screen.getByText("Network request failed")).toBeTruthy();
  expect(screen.queryByText("No workspaces yet")).toBeNull();
  // Retry is not the same action, so creating stays available.
  expect(screen.getByTestId("new-workspace")).toBeTruthy();
  await actAsync(() => {
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
  });
  expect(onRefresh).toHaveBeenCalledTimes(1);
  tree.unmount();
});

it("starts, stops and removes workspaces from their row menu", async () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  const { client, onRefresh, tree } = renderSheet();
  await screen.findByTestId("form-section-running");

  fireEvent.press(screen.getByRole("button", { name: "Actions for docs" }));
  fireEvent.press(screen.getByRole("button", { name: "Start" }));
  await waitFor(() => {
    expect(client.workspaces.resume).toHaveBeenCalledWith("ws-docs");
  });
  await waitFor(() => {
    expect(onRefresh).toHaveBeenCalled();
  });

  fireEvent.press(screen.getByRole("button", { name: "Actions for api" }));
  fireEvent.press(screen.getByRole("button", { name: "Stop" }));
  await waitFor(() => {
    expect(client.workspaces.stop).toHaveBeenCalledWith("ws-api");
  });

  fireEvent.press(screen.getByRole("button", { name: "Actions for api" }));
  fireEvent.press(screen.getByRole("button", { name: "Remove workspace" }));
  expect(alert.mock.calls.at(-1)?.[0]).toBe("Remove workspace?");
  expect(client.workspaces.delete).not.toHaveBeenCalled();
  await actAsync(() => {
    alertButton(alert, "Remove").onPress?.();
  });
  expect(client.workspaces.delete).toHaveBeenCalledWith("ws-api");
  tree.unmount();
});

it("resets or updates a workspace only after confirming the data loss", async () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  const { client, tree } = renderSheet();
  await screen.findByTestId("form-section-running");
  fireEvent.press(screen.getByRole("button", { name: "Actions for api" }));
  fireEvent.press(screen.getByRole("button", { name: "Update to v4" }));
  expect(alert.mock.calls.at(-1)?.[1]).toContain("permanently deleted");
  expect(alert.mock.calls.at(-1)?.[1]).toContain("https://github.com/acme/api");
  await actAsync(() => {
    alertButton(alert, "Update to v4").onPress?.();
  });
  expect(client.workspaces.recreate).toHaveBeenCalledWith(
    "ws-api",
    "version-4",
  );
  tree.unmount();
});

it("edits plugins and credentials on the pushed Plugins & Credentials page", async () => {
  const { client, tree } = renderSheet();
  await screen.findByTestId("form-section-running");
  fireEvent.press(screen.getByRole("button", { name: "Details for api" }));
  const sheet = await screen.findByTestId("workspace-detail-sheet");
  fireEvent.press(
    await within(sheet).findByRole("link", {
      name: "Plugins & Credentials, None",
    }),
  );
  let page = await within(sheet).findByTestId("workspace-access-page");

  // Enabling the plugin attaches the only token; its picker shows it.
  fireEvent.press(within(page).getByRole("switch", { name: "GitHub" }));
  const picker = within(page).getByTestId(
    "requirement-plugin-github-requirement",
  );
  expect(
    within(picker).getByRole("button", { name: "Personal GitHub" }),
  ).toBeSelected();
  expect(
    within(page).getByText("GitHub token · Personal · Used by GitHub"),
  ).toBeTruthy();

  // Without the token the parent page names what is missing.
  fireEvent.press(
    within(page).getByRole("switch", { name: "Personal GitHub" }),
  );
  fireEvent.press(within(sheet).getByRole("button", { name: "Back" }));
  expect(
    within(sheet).getByRole("link", {
      name: "Plugins & Credentials, Missing GitHub token credential",
    }),
  ).toBeTruthy();
  expect(screen.getByTestId("workspace-save")).toBeDisabled();

  // Choosing it in the plugin's picker unblocks saving.
  fireEvent.press(
    within(sheet).getByRole("link", {
      name: "Plugins & Credentials, Missing GitHub token credential",
    }),
  );
  page = await within(sheet).findByTestId("workspace-access-page");
  fireEvent.press(
    within(
      within(page).getByTestId("requirement-plugin-github-requirement"),
    ).getByRole("button", { name: "Personal GitHub" }),
  );
  fireEvent.press(within(sheet).getByRole("button", { name: "Back" }));
  expect(
    within(sheet).getByRole("link", {
      name: "Plugins & Credentials, GitHub · 1 credential",
    }),
  ).toBeTruthy();
  fireEvent.press(screen.getByTestId("workspace-save"));
  await waitFor(() => {
    expect(client.workspaces.update).toHaveBeenCalledWith("ws-api", {
      name: "api",
      credential_ids: ["credential-github"],
      plugin_ids: ["plugin-github"],
    });
  });
  tree.unmount();
});

it("attaches plugin credentials and blocks creation without them", async () => {
  const { client, onRefresh, tree } = renderSheet();
  await screen.findByTestId("form-section-running");
  fireEvent.press(screen.getByRole("button", { name: "New workspace" }));
  const sheet = await screen.findByTestId("create-workspace-sheet");
  await waitFor(() => {
    expect(within(sheet).getByRole("switch", { name: "GitHub" })).toBeTruthy();
  });

  fireEvent.changeText(within(sheet).getByLabelText("Name"), "billing");
  fireEvent.changeText(
    within(sheet).getByLabelText("Repository URL"),
    "https://github.com/acme/billing",
  );
  fireEvent.press(
    within(sheet).getByRole("button", { name: "Add repository" }),
  );
  // Enabling the plugin attaches the only matching credential.
  fireEvent.press(within(sheet).getByRole("switch", { name: "GitHub" }));
  expect(within(sheet).getByText("Uses GitHub token")).toBeTruthy();
  expect(
    within(sheet).getByRole("switch", { name: "Personal GitHub" }),
  ).toBeChecked();

  // Without it, creation is blocked.
  fireEvent.press(
    within(sheet).getByRole("switch", { name: "Personal GitHub" }),
  );
  expect(
    within(sheet).getByText("Choose a credential for GitHub token"),
  ).toBeTruthy();
  expect(screen.getByTestId("workspace-create")).toBeDisabled();

  fireEvent.press(
    within(sheet).getByRole("switch", { name: "Personal GitHub" }),
  );
  fireEvent.press(within(sheet).getByRole("button", { name: "Increase CPU" }));
  fireEvent.press(screen.getByTestId("workspace-create"));
  await waitFor(() => {
    expect(client.workspaces.create).toHaveBeenCalledWith({
      name: "billing",
      image_id: "instance-ubuntu",
      repos: ["https://github.com/acme/billing"],
      credential_ids: ["credential-github"],
      plugin_ids: ["plugin-github"],
      runner_id: "runner-1",
      qemu_vcpus: 3,
      qemu_memory_mb: 4096,
      qemu_disk_size_gb: 50,
    });
  });
  await waitFor(() => {
    expect(onRefresh).toHaveBeenCalled();
  });
  expect(screen.queryByTestId("create-workspace-sheet")).toBeNull();
  tree.unmount();
});

it("creates Windows workspaces with at least the image minimums", async () => {
  const client = mockClient();
  client.images.listDefinitions.mockResolvedValue([
    {
      id: "def-ubuntu",
      name: "Windows 11",
      is_active: true,
      status: "active",
      guest_os: "windows",
      minimums: { vcpus: 2, memory_mb: 8192, disk_size_gb: 64 },
    },
  ]);
  const { tree } = renderSheet(client);
  await screen.findByTestId("form-section-running");
  fireEvent.press(screen.getByRole("button", { name: "New workspace" }));
  const sheet = await screen.findByTestId("create-workspace-sheet");
  await waitFor(() => {
    expect(
      within(sheet).getByRole("button", { name: "Windows 11 · Windows" }),
    ).toBeTruthy();
  });

  fireEvent.changeText(within(sheet).getByLabelText("Name"), "windows");
  fireEvent.press(screen.getByTestId("workspace-create"));
  await waitFor(() => {
    expect(client.workspaces.create).toHaveBeenCalledWith(
      expect.objectContaining({
        image_id: "instance-ubuntu",
        qemu_vcpus: 2,
        qemu_memory_mb: 8192,
        qemu_disk_size_gb: 64,
      }),
    );
  });
  tree.unmount();
});

it("marks shared workspaces and offers members only what their access allows", async () => {
  const used = { ...docs, access: "use" as const, sharing: "use" as const };
  const previewed = {
    ...api,
    access: "previews" as const,
    sharing: "previews" as const,
  };
  const { onOpenWorkspace, tree } = renderSheet(mockClient(), [
    previewed,
    used,
  ]);
  await screen.findByTestId("form-section-running");

  // A previews-only share names its owner, takes no update and opens its
  // details: mobile has no previews.
  const row = screen.getByRole("button", {
    name: /^api, Running · Shared by Ada Lovelace/,
  });
  expect(within(row).queryByText("Update")).toBeNull();
  fireEvent.press(row);
  expect(onOpenWorkspace).not.toHaveBeenCalled();
  expect(await screen.findByTestId("workspace-detail-sheet")).toBeTruthy();
  expect(
    screen.getByText("Open its web previews in the web app."),
  ).toBeTruthy();

  fireEvent.press(screen.getByRole("button", { name: "Actions for docs" }));
  for (const hidden of ["Start", "Capture image", "Remove workspace"])
    expect(screen.queryByRole("button", { name: hidden })).toBeNull();
  expect(screen.getByRole("button", { name: "Details" })).toBeTruthy();
  fireEvent.press(screen.getByRole("button", { name: "Open chat" }));
  expect(onOpenWorkspace).toHaveBeenCalledWith(used);
  tree.unmount();
});
