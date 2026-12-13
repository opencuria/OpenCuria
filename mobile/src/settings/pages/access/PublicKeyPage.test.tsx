import { fireEvent, screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { PublicKeyPage } from "./PublicKeyPage";

describe("PublicKeyPage", () => {
  it("shows an SSH key credential's public half", async () => {
    const publicKey = jest.fn(() =>
      Promise.resolve({ public_key: "ssh-ed25519 AAAA" }),
    );
    renderSettingsPage(<PublicKeyPage credentialId="cred-1" />, {
      client: mockClient({ credentials: { publicKey } }),
    });
    expect(
      await screen.findByText("Public key: ssh-ed25519 AAAA"),
    ).toBeTruthy();
    expect(publicKey).toHaveBeenCalledWith("cred-1");
  });

  it("retries a key that could not load", async () => {
    const publicKey = jest
      .fn()
      .mockRejectedValueOnce(new Error("Credential not found"))
      .mockResolvedValueOnce({ public_key: "ssh-rsa B" });
    renderSettingsPage(<PublicKeyPage credentialId="cred-1" />, {
      client: mockClient({ credentials: { publicKey } }),
    });
    expect(await screen.findByText("Couldn’t load public key")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Public key: ssh-rsa B")).toBeTruthy();
  });
});
