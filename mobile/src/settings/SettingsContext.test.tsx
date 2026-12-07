import { renderHook } from "@testing-library/react-native";
import { useSettings, useSettingsNavigation } from "./SettingsContext";
import { mockClient, renderSettingsHook } from "./testUtils";

describe("SettingsContext", () => {
  it("gives pages the environment of Settings", () => {
    const client = mockClient({});
    const { result, environment } = renderSettingsHook(() => useSettings(), {
      client,
      admin: false,
    });
    expect(result.current).toBe(environment);
    expect(result.current.client).toBe(client);
    expect(result.current.isAdmin).toBe(false);
  });

  it("refuses to work outside Settings", () => {
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    const outside = () => renderHook(useSettings);
    expect(outside).toThrow("useSettings must be used inside Settings.");
    jest.restoreAllMocks();
  });

  it("navigates nowhere outside Settings", () => {
    const { result } = renderHook(() => useSettingsNavigation());
    expect(() => {
      result.current.push("plugins");
      result.current.pop();
      result.current.replace("plugins");
      result.current.popToRoot();
      result.current.close();
      result.current.present(null);
    }).not.toThrow();
  });

  it("gives pages the navigation of Settings", () => {
    const { result, navigation } = renderSettingsHook(
      () => useSettingsNavigation(),
      { client: mockClient({}) },
    );
    result.current.push("runners");
    expect(navigation.push).toHaveBeenCalledWith("runners");
  });
});
