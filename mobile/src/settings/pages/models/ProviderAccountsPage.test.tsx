import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { providerAccountInfo } from "@opencuria/chat-core/providerAccounts";
import { present } from "../../../platform/expectations.fixtures";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { account } from "./models.fixtures";
import { ProviderAccountsPage } from "./ProviderAccountsPage";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

const openrouter = present(providerAccountInfo("openrouter"));

const work = account({
  id: "a1",
  label: "Work",
  is_active: true,
  can_manage: true,
});
const shared = account({
  id: "a2",
  label: "Team",
  scope: "organization",
  is_active: false,
  can_manage: false,
});
const broken = account({
  id: "a3",
  label: "Old",
  is_active: false,
  connected: false,
});
const other = account({ id: "a4", provider: "chatgpt", label: "ChatGPT" });

function accountsPage(
  list: jest.Mock,
  select: jest.Mock = jest.fn(() => Promise.resolve()),
) {
  const onCatalogChanged = jest.fn();
  const view = renderSettingsPage(
    <ProviderAccountsPage provider={openrouter} />,
    {
      client: mockClient({ providerAccounts: { list, select } }),
      environment: { onCatalogChanged },
    },
  );
  return { ...view, select, onCatalogChanged };
}

beforeEach(() => {
  mockToasts.length = 0;
});

describe("ProviderAccountsPage", () => {
  it("lists the provider's accounts with their scope and connection", async () => {
    accountsPage(jest.fn(() => Promise.resolve([work, shared, broken, other])));
    expect(
      await screen.findByRole("button", { name: "Work, Personal" }),
    ).toBeSelected();
    expect(
      screen.getByRole("button", { name: "Team, Organization shared" }),
    ).not.toBeSelected();
    expect(
      screen.getByRole("button", { name: "Old, Personal · Not connected" }),
    ).toBeDisabled();
    expect(screen.queryByText("ChatGPT")).toBeNull();
  });

  it("switches new responses to another account and reloads the catalogs", async () => {
    const list = jest.fn(() => Promise.resolve([work, shared]));
    const { select, onCatalogChanged } = accountsPage(list);
    fireEvent.press(
      await screen.findByRole("button", { name: "Team, Organization shared" }),
    );
    await waitFor(() => {
      expect(onCatalogChanged).toHaveBeenCalled();
    });
    expect(select).toHaveBeenCalledWith("openrouter", "a2");
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("uses no account on request, once one is active", async () => {
    const { select } = accountsPage(jest.fn(() => Promise.resolve([work])));
    fireEvent.press(
      await screen.findByRole("button", { name: "Use no account" }),
    );
    await waitFor(() => {
      expect(select).toHaveBeenCalledWith("openrouter", null);
    });
  });

  it("cannot use no account when none is active", async () => {
    accountsPage(jest.fn(() => Promise.resolve([shared])));
    expect(
      await screen.findByRole("button", { name: "Use no account" }),
    ).toBeDisabled();
  });

  it("edits only accounts the user manages", async () => {
    const { navigation } = accountsPage(
      jest.fn(() => Promise.resolve([work, shared])),
    );
    fireEvent.press(await screen.findByRole("button", { name: "Edit Work" }));
    expect(navigation.push).toHaveBeenCalledWith(
      "provider-account:openrouter:a1",
    );
    expect(screen.queryByRole("button", { name: "Edit Team" })).toBeNull();
  });

  it("explains a failed switch", async () => {
    accountsPage(
      jest.fn(() => Promise.resolve([work, shared])),
      jest.fn(() => Promise.reject(new Error("Account revoked"))),
    );
    fireEvent.press(
      await screen.findByRole("button", { name: "Team, Organization shared" }),
    );
    await waitFor(() => {
      expect(mockToasts).toEqual([
        {
          title: "Failed to change active account",
          message: "Account revoked",
          tone: "error",
        },
      ]);
    });
  });

  it("adds the first account from the empty state", async () => {
    const { navigation } = accountsPage(
      jest.fn(() => Promise.resolve([other])),
    );
    expect(await screen.findByText("No accounts yet")).toBeTruthy();
    fireEvent.press(screen.getByTestId("empty-add-provider-account"));
    expect(navigation.push).toHaveBeenCalledWith(
      "provider-account:openrouter:new",
    );
  });
});
