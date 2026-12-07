import { act, fireEvent, screen } from "@testing-library/react-native";
import type { ImageDefinition } from "@opencuria/client/types/images";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { definition } from "./infrastructure.fixtures";
import { ImageDefinitionsPage } from "./ImageDefinitionsPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const summary = (counts: Partial<ImageDefinition["runner_build_summary"]>) => ({
  active: 0,
  building: 0,
  failed: 0,
  removing: 0,
  inactive: 0,
  ...counts,
});

function definitionsPage(list: jest.Mock, admin = true) {
  return renderSettingsPage(<ImageDefinitionsPage />, {
    client: mockClient({ images: { listDefinitions: list } }),
    admin,
  });
}

describe("ImageDefinitionsPage", () => {
  it("lists the recipes with one status across runners and opens one", async () => {
    const list = jest.fn(() =>
      Promise.resolve([
        {
          ...definition,
          is_standard: true,
          runner_build_summary: summary({ active: 1 }),
        },
      ]),
    );
    const { navigation } = definitionsPage(list);
    fireEvent.press(
      await screen.findByRole("button", {
        name: "Python, Ready · Standard · ubuntu:22.04",
      }),
    );
    expect(navigation.push).toHaveBeenCalledWith("image-definition:d1");
  });

  it("lets admins create a definition, from the list or its empty state", async () => {
    const { navigation } = definitionsPage(jest.fn(() => Promise.resolve([])));
    expect(await screen.findByText("No image definitions yet")).toBeTruthy();
    fireEvent.press(screen.getByTestId("empty-new-image-definition"));
    expect(navigation.push).toHaveBeenCalledWith("image-definition-editor:new");
  });

  it("offers members no way to create one", async () => {
    definitionsPage(
      jest.fn(() => Promise.resolve([definition])),
      false,
    );
    expect(await screen.findByText("Python")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "New definition" })).toBeNull();
  });

  it("polls while a build runs", async () => {
    jest.useFakeTimers();
    const building = {
      ...definition,
      runner_build_summary: summary({ building: 1 }),
    };
    const list = jest
      .fn()
      .mockResolvedValueOnce([building])
      .mockResolvedValue([definition]);
    definitionsPage(list);
    await act(() => Promise.resolve());
    expect(screen.getByRole("button", { name: /Python, Building/ })).toBeBusy();
    await act(async () => {
      jest.advanceTimersByTime(3_000);
      await Promise.resolve();
    });
    expect(list).toHaveBeenCalledTimes(2);
    expect(await screen.findByText("Not built · ubuntu:22.04")).toBeTruthy();
    await act(async () => {
      jest.advanceTimersByTime(6_000);
      await Promise.resolve();
    });
    expect(list).toHaveBeenCalledTimes(2);
    jest.useRealTimers();
  });

  it("offers a retry when the list could not load", async () => {
    const list = jest
      .fn()
      .mockRejectedValueOnce(new Error("Offline"))
      .mockResolvedValueOnce([definition]);
    definitionsPage(list);
    expect(
      await screen.findByText("Couldn’t load image definitions"),
    ).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Python")).toBeTruthy();
  });
});
