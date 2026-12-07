import { fireEvent, screen } from "@testing-library/react-native";
import { MissingItemPage } from "./MissingItemPage";
import { mockClient, renderSettingsPage } from "./testUtils";

const unavailable = {
  title: "Runner unavailable",
  description: "It was removed.",
};
const page = (resource: {
  data: unknown;
  error: string | null;
  reload: () => Promise<unknown>;
}) => (
  <MissingItemPage
    title="Runner"
    things="runner"
    resource={resource}
    unavailable={unavailable}
  />
);
const client = mockClient({});

describe("MissingItemPage", () => {
  it("loads while its list loads", () => {
    renderSettingsPage(
      page({ data: undefined, error: null, reload: jest.fn() }),
      { client },
    );
    expect(screen.getByText("Loading")).toBeTruthy();
  });

  it("offers a retry when its list failed", () => {
    const reload = jest.fn(() => Promise.resolve());
    renderSettingsPage(page({ data: undefined, error: "Offline", reload }), {
      client,
    });
    expect(screen.getByText("Couldn’t load runner")).toBeTruthy();
    expect(screen.getByText("Offline")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(reload).toHaveBeenCalled();
  });

  it("says the item no longer exists when the list loaded without it", () => {
    renderSettingsPage(page({ data: [], error: null, reload: jest.fn() }), {
      client,
    });
    expect(screen.getByText("Runner unavailable")).toBeTruthy();
    expect(screen.getByText("It was removed.")).toBeTruthy();
    expect(screen.queryByText("Loading")).toBeNull();
  });
});
