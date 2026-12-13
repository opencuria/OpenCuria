import { act, renderHook } from "@testing-library/react-native";
import { KeyboardController } from "react-native-keyboard-controller";
import { useChatSheets } from "./useChatSheets";

interface Props {
  contextKey: string;
  offline: boolean;
}

function sheets(initialProps: Props = { contextKey: "a", offline: false }) {
  const setError = jest.fn();
  const hook = renderHook(
    (props: Props) =>
      useChatSheets({
        ...props,
        offlineSheets: new Set(["apps"]),
        setError,
      }),
    { initialProps },
  );
  return { hook, setError };
}

describe("useChatSheets", () => {
  it("closes the keyboard before a sheet opens, and closes only that sheet", () => {
    const dismiss = jest.spyOn(KeyboardController, "dismiss");
    const { hook } = sheets();
    act(() => {
      hook.result.current.openSheet("tools");
    });
    expect(dismiss).toHaveBeenCalled();
    expect(hook.result.current.sheet).toBe("tools");
    act(() => {
      hook.result.current.closeSheet("apps");
    });
    expect(hook.result.current.sheet).toBe("tools");
    act(() => {
      hook.result.current.closeSheet("tools");
    });
    expect(hook.result.current.sheet).toBeNull();
  });

  it("shows a file in the viewer sheet and closes both", () => {
    const { hook } = sheets();
    act(() => {
      hook.result.current.openFile("/w/a.ts");
    });
    expect(hook.result.current.sheet).toBe("file");
    expect(hook.result.current.file).toBe("/w/a.ts");
    act(() => {
      hook.result.current.closeFile();
    });
    expect(hook.result.current.sheet).toBeNull();
    expect(hook.result.current.file).toBeNull();
  });

  it("closes the file viewer for another chat but keeps other sheets", () => {
    const { hook } = sheets();
    act(() => {
      hook.result.current.openFile("/w/a.ts");
    });
    hook.rerender({ contextKey: "b", offline: false });
    expect(hook.result.current.sheet).toBeNull();
    expect(hook.result.current.file).toBeNull();
    act(() => {
      hook.result.current.openSheet("tools");
    });
    hook.rerender({ contextKey: "c", offline: false });
    expect(hook.result.current.sheet).toBe("tools");
  });

  it("going offline closes the sheets that need a connection and clears the error", () => {
    const { hook, setError } = sheets();
    act(() => {
      hook.result.current.openSheet("tools");
      hook.result.current.setOfflineNoticeHidden(true);
    });
    hook.rerender({ contextKey: "a", offline: true });
    expect(hook.result.current.sheet).toBeNull();
    expect(hook.result.current.offlineNoticeHidden).toBe(false);
    expect(setError).toHaveBeenCalledWith(null);
  });

  it("keeps the sheets that work offline", () => {
    const { hook } = sheets();
    act(() => {
      hook.result.current.openSheet("apps");
    });
    hook.rerender({ contextKey: "a", offline: true });
    expect(hook.result.current.sheet).toBe("apps");
  });

  it("coming back online shows the notice again and keeps the sheet", () => {
    const { hook, setError } = sheets({ contextKey: "a", offline: true });
    act(() => {
      hook.result.current.openSheet("tools");
      hook.result.current.setOfflineNoticeHidden(true);
    });
    hook.rerender({ contextKey: "a", offline: false });
    expect(hook.result.current.sheet).toBe("tools");
    expect(hook.result.current.offlineNoticeHidden).toBe(false);
    expect(setError).toHaveBeenCalledWith(null);
  });
});
