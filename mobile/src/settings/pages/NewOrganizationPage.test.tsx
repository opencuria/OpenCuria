import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../testUtils";
import { NewOrganizationPage } from "./NewOrganizationPage";

const mockToasts: unknown[] = [];
jest.mock("../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));
const client = mockClient({});

beforeEach(() => {
  mockToasts.length = 0;
});

describe("NewOrganizationPage", () => {
  it("creates the organization with the trimmed name and closes settings", async () => {
    const createOrganization = jest.fn(() => Promise.resolve());
    const { navigation } = renderSettingsPage(<NewOrganizationPage />, {
      client,
      environment: { createOrganization },
    });
    const create = screen.getByRole("button", { name: "Create" });
    expect(create).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Organization name"), "  ");
    expect(create).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Organization name"), " Acme ");
    fireEvent.press(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => {
      expect(navigation.close).toHaveBeenCalled();
    });
    expect(createOrganization).toHaveBeenCalledWith("Acme");
  });

  it("creates from the keyboard's submit key once", async () => {
    let finish: () => void = () => undefined;
    const createOrganization = jest.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    renderSettingsPage(<NewOrganizationPage />, {
      client,
      environment: { createOrganization },
    });
    const field = screen.getByLabelText("Organization name");
    fireEvent.changeText(field, "Acme");
    fireEvent(field, "submitEditing");
    fireEvent(field, "submitEditing");
    expect(createOrganization).toHaveBeenCalledTimes(1);
    finish();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Create" })).not.toBeDisabled();
    });
  });

  it("asks for another name when creating fails", async () => {
    const createOrganization = jest.fn(() => Promise.reject(new Error("")));
    const { navigation } = renderSettingsPage(<NewOrganizationPage />, {
      client,
      environment: { createOrganization },
    });
    fireEvent.changeText(screen.getByLabelText("Organization name"), "Acme");
    fireEvent.press(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => {
      expect(mockToasts).toEqual([
        {
          title: "Could not create organization",
          message: "Please try a different name.",
          tone: "error",
        },
      ]);
    });
    expect(navigation.close).not.toHaveBeenCalled();
  });
});
