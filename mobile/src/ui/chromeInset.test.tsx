import type { ReactNode } from "react";
import { renderHook } from "@testing-library/react-native";
import { makeMutable } from "react-native-reanimated";
import {
  ChromeInsetContext,
  HiddenBottomContext,
  useChromeTopInset,
  useHiddenBottom,
} from "./chromeInset";

describe("chromeInset", () => {
  it("has no chrome inset and nothing hidden outside headers and sheets", () => {
    expect(renderHook(() => useChromeTopInset()).result.current).toBe(0);
    expect(renderHook(() => useHiddenBottom()).result.current.get()).toBe(0);
  });

  it("reads the inset of the header and the hidden part of the sheet", () => {
    const hidden = makeMutable(120);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <ChromeInsetContext.Provider value={96}>
        <HiddenBottomContext.Provider value={hidden}>
          {children}
        </HiddenBottomContext.Provider>
      </ChromeInsetContext.Provider>
    );
    expect(
      renderHook(() => useChromeTopInset(), { wrapper }).result.current,
    ).toBe(96);
    expect(
      renderHook(() => useHiddenBottom(), { wrapper }).result.current,
    ).toBe(hidden);
  });
});
