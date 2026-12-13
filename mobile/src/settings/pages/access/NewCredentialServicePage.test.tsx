import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import { mockClient, renderSettingsPage, testService } from "../../testUtils";
import { NewCredentialServicePage } from "./NewCredentialServicePage";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

function newServicePage(
  create: jest.Mock = jest.fn((input: Partial<CredentialService>) =>
    Promise.resolve(testService({ id: "svc-new", ...input })),
  ),
) {
  const list = jest.fn(() => Promise.resolve([testService({})]));
  const view = renderSettingsPage(<NewCredentialServicePage />, {
    client: mockClient({ credentialServices: { list, create } }),
  });
  return { ...view, create };
}
const type = (label: string) => {
  fireEvent.press(screen.getByRole("button", { name: label }));
};
/** Types into the text row with `id`. */
const enter = (id: string, value: string) => {
  fireEvent.changeText(screen.getByTestId(id), value);
};
const createButton = () => screen.getByRole("button", { name: "Create" });

beforeEach(() => {
  mockToasts.length = 0;
});

describe("NewCredentialServicePage", () => {
  it("creates an environment variable service with the name in capitals", async () => {
    const { create, navigation, environment } = newServicePage();
    await act(() => Promise.resolve());
    expect(createButton()).toBeDisabled();
    enter("name", " GitHub Enterprise ");
    enter("env-var", "ghe_token");
    expect(screen.getByTestId("env-var")).toHaveProp("value", "GHE_TOKEN");
    enter("description", " Repository access ");
    fireEvent.press(createButton());
    await waitFor(() => {
      expect(navigation.pop).toHaveBeenCalled();
    });
    expect(create).toHaveBeenCalledWith({
      name: "GitHub Enterprise",
      slug: "",
      description: "Repository access",
      credential_type: "env",
      label: "",
      env_var_name: "GHE_TOKEN",
    });
    expect(
      environment.resources
        .get<CredentialService[]>("credential-services:organization")
        .data?.map(({ id }) => id),
    ).toContain("svc-new");
    expect(mockToasts).toEqual([{ title: "Service created", tone: "success" }]);
  });

  it("explains an invalid variable name and a name without letters", async () => {
    newServicePage();
    await act(() => Promise.resolve());
    enter("name", "!!!");
    enter("env-var", "1TOKEN");
    expect(screen.getByText("Use letters or digits in the name.")).toBeTruthy();
    expect(
      screen.getByText(
        "Use letters, digits and underscores, starting with a letter, e.g. GITHUB_TOKEN.",
      ),
    ).toBeTruthy();
    expect(createButton()).toBeDisabled();
  });

  it("asks a file service for its path and an MCP OAuth service for its endpoint", async () => {
    const { create } = newServicePage();
    await act(() => Promise.resolve());
    enter("name", "Cloud");
    type("Credential file");
    expect(
      screen.getByText("Written to this path in workspaces."),
    ).toBeTruthy();
    type("MCP OAuth");
    enter("oauth-url", "https://user@mcp.example.com/mcp");
    expect(
      screen.getByText(
        "Use an HTTPS URL without credentials, query or fragment.",
      ),
    ).toBeTruthy();
    enter("oauth-url", "https://mcp.example.com/mcp");
    fireEvent.press(createButton());
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith(
        expect.objectContaining({
          credential_type: "mcp_oauth",
          oauth_server_url: "https://mcp.example.com/mcp",
        }),
      );
    });
  });

  it("needs no target for SSH key pairs", async () => {
    const { create } = newServicePage();
    await act(() => Promise.resolve());
    enter("name", "Deploy keys");
    type("SSH key pair");
    expect(
      screen.getByText("An Ed25519 key pair is generated for each credential."),
    ).toBeTruthy();
    expect(screen.queryByTestId("env-var")).toBeNull();
    fireEvent.press(createButton());
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith(
        expect.objectContaining({ credential_type: "ssh_key" }),
      );
    });
  });

  it("stays on the page when creating fails", async () => {
    const { navigation } = newServicePage(
      jest.fn(() => Promise.reject(new Error("Slug taken"))),
    );
    await act(() => Promise.resolve());
    enter("name", "GitHub");
    enter("env-var", "GITHUB_TOKEN");
    fireEvent.press(createButton());
    await waitFor(() => {
      expect(mockToasts).toEqual([
        {
          title: "Failed to create service",
          message: "Slug taken",
          tone: "error",
        },
      ]);
    });
    expect(navigation.pop).not.toHaveBeenCalled();
  });
});
