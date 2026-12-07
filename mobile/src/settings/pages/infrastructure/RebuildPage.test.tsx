import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { RebuildPage } from "./RebuildPage";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

beforeEach(() => {
  mockToasts.length = 0;
});

function rebuildPage(updateRunnerBuild: jest.Mock) {
  return renderSettingsPage(<RebuildPage definitionId="d1" runnerId="r1" />, {
    client: mockClient({ images: { updateRunnerBuild } }),
  });
}

describe("RebuildPage", () => {
  it("rebuilds with the trimmed note, refreshes the builds and goes back", async () => {
    const updateRunnerBuild = jest.fn(() => Promise.resolve({}));
    const { navigation, environment } = rebuildPage(updateRunnerBuild);
    const invalidate = jest.spyOn(environment.resources, "invalidate");
    fireEvent.changeText(
      screen.getByLabelText("What changed?"),
      "  Added Playwright ",
    );
    fireEvent.press(screen.getByRole("button", { name: "Rebuild" }));
    await waitFor(() => {
      expect(navigation.pop).toHaveBeenCalled();
    });
    expect(updateRunnerBuild).toHaveBeenCalledWith("d1", "r1", {
      action: "rebuild",
      message: "Added Playwright",
    });
    expect(invalidate).toHaveBeenCalled();
    expect(mockToasts).toEqual([{ title: "Rebuild started", tone: "success" }]);
  });

  it("sends no note when none was written, and keeps notes short", async () => {
    const updateRunnerBuild = jest.fn(() => Promise.resolve({}));
    rebuildPage(updateRunnerBuild);
    const field = screen.getByLabelText("What changed?");
    fireEvent.changeText(field, "x".repeat(600));
    expect(field).toHaveProp("value", "x".repeat(500));
    fireEvent.changeText(field, "   ");
    fireEvent.press(screen.getByRole("button", { name: "Rebuild" }));
    await waitFor(() => {
      expect(updateRunnerBuild).toHaveBeenCalledWith("d1", "r1", {
        action: "rebuild",
      });
    });
  });

  it("stays on the page when the rebuild fails", async () => {
    const updateRunnerBuild = jest.fn(() =>
      Promise.reject(new Error("Runner offline")),
    );
    const { navigation } = rebuildPage(updateRunnerBuild);
    fireEvent.press(screen.getByRole("button", { name: "Rebuild" }));
    await waitFor(() => {
      expect(mockToasts).toEqual([
        { title: "Rebuild failed", message: "Runner offline", tone: "error" },
      ]);
    });
    expect(navigation.pop).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Rebuild" })).not.toBeDisabled();
  });
});
