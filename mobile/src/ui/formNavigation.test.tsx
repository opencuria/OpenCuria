import { renderHook } from "@testing-library/react-native";
import type { ReactNode } from "react";
import { FormNavigationContext, useFormNavigation } from "./formNavigation";

describe("useFormNavigation", () => {
  it("is null in a standalone form", () => {
    expect(renderHook(() => useFormNavigation()).result.current).toBeNull();
  });

  it("pushes link rows through the enclosing settings navigator", () => {
    const push = jest.fn();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <FormNavigationContext.Provider value={{ push }}>
        {children}
      </FormNavigationContext.Provider>
    );
    const { result } = renderHook(() => useFormNavigation(), { wrapper });
    result.current?.push("/plugins/new");
    expect(push).toHaveBeenCalledWith("/plugins/new");
  });
});
