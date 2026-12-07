import {
  act,
  render,
  renderHook,
  waitFor,
} from "@testing-library/react-native";
import * as SecureStore from "expo-secure-store";
import type { ReactNode } from "react";
import { useColorScheme } from "react-native";
import { getTheme, ThemeProvider, useTheme, type ThemeMode } from "./theme";

jest.mock("expo-secure-store", () => ({
  getItemAsync: jest.fn(() => Promise.resolve(null)),
  setItemAsync: jest.fn(() => Promise.resolve()),
}));
jest.mock("react-native/Libraries/Utilities/useColorScheme", () => ({
  __esModule: true,
  default: jest.fn(() => "light"),
}));

const scheme = jest.mocked(useColorScheme);
const getItem = jest.mocked(SecureStore.getItemAsync);
const setItem = jest.mocked(SecureStore.setItemAsync);

beforeEach(() => {
  scheme.mockReturnValue("light");
  getItem.mockReset().mockResolvedValue(null);
  setItem.mockReset().mockResolvedValue();
});

function provider(props: { initialMode?: ThemeMode; persist?: boolean } = {}) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <ThemeProvider {...props}>{children}</ThemeProvider>;
  };
}

describe("ThemeProvider", () => {
  it("follows the system appearance by default", () => {
    scheme.mockReturnValue("dark");
    const { result } = renderHook(() => useTheme(), { wrapper: provider() });
    expect(result.current.mode).toBe("system");
    expect(result.current.theme).toBe(getTheme("dark"));
  });

  it("uses a chosen appearance over the system's without remembering it", () => {
    scheme.mockReturnValue("dark");
    const { result } = renderHook(() => useTheme(), {
      wrapper: provider({ initialMode: "light" }),
    });
    expect(result.current.theme.scheme).toBe("light");
    act(() => {
      result.current.setMode("dark");
    });
    expect(result.current.theme.scheme).toBe("dark");
    expect(getItem).not.toHaveBeenCalled();
    expect(setItem).not.toHaveBeenCalled();
  });

  it("restores and remembers the Appearance choice when it persists", async () => {
    getItem.mockResolvedValue("dark");
    const { result } = renderHook(() => useTheme(), {
      wrapper: provider({ persist: true }),
    });
    await waitFor(() => {
      expect(result.current.mode).toBe("dark");
    });
    act(() => {
      result.current.setMode("light");
    });
    expect(result.current.theme.scheme).toBe("light");
    expect(setItem).toHaveBeenCalledWith("opencuria.appearance.v1", "light");
  });

  it("ignores an unknown saved value and a store that fails", async () => {
    getItem.mockResolvedValue("sepia");
    const saved = renderHook(() => useTheme(), {
      wrapper: provider({ persist: true }),
    });
    await act(async () => {
      await getItem.mock.results[0]?.value;
    });
    expect(saved.result.current.mode).toBe("system");
    getItem.mockRejectedValue(new Error("locked"));
    setItem.mockRejectedValue(new Error("locked"));
    const failing = renderHook(() => useTheme(), {
      wrapper: provider({ persist: true }),
    });
    act(() => {
      failing.result.current.setMode("dark");
    });
    await waitFor(() => {
      expect(setItem).toHaveBeenCalled();
    });
    expect(failing.result.current.mode).toBe("dark");
  });
});

describe("useTheme", () => {
  it("refuses to work outside the provider", () => {
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    function Orphan() {
      useTheme();
      return null;
    }
    expect(() => render(<Orphan />)).toThrow(
      "useTheme must be used inside an OpenCuria ThemeProvider.",
    );
    jest.restoreAllMocks();
  });
});
