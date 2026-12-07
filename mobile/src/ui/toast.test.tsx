import { act, render, renderHook } from "@testing-library/react-native";
import type { ReactNode } from "react";
import { Text } from "react-native";
import { armToast, dismissToast, showToast, useToastHost } from "./toast";

afterEach(() => {
  act(() => {
    dismissToast();
  });
  jest.useRealTimers();
});

function host() {
  return renderHook(() => useToastHost());
}

function show(options: Parameters<typeof showToast>[0]): number {
  let id = 0;
  act(() => {
    id = showToast(options);
  });
  return id;
}

describe("toast", () => {
  it("shows a new toast in place of the visible one, with a duration by tone", () => {
    const screen = host();
    show({ title: "Saved", tone: "success" });
    expect(screen.result.current).toMatchObject({
      title: "Saved",
      tone: "success",
      duration: 2600,
    });
    const id = show({ title: "Failed", message: "Offline", tone: "error" });
    expect(screen.result.current).toEqual({
      id,
      title: "Failed",
      message: "Offline",
      tone: "error",
      duration: 6000,
    });
    show({ title: "Note" });
    expect(screen.result.current).toMatchObject({
      tone: "info",
      duration: 2600,
    });
    show({ title: "Careful", tone: "warning", duration: 100 });
    expect(screen.result.current).toMatchObject({ duration: 100 });
  });

  it("shows no message for an empty one", () => {
    const screen = host();
    show({ title: "Failed", message: "", tone: "error" });
    expect(screen.result.current?.message).toBeUndefined();
    show({ title: "Failed", message: undefined });
    expect(screen.result.current?.message).toBeUndefined();
  });

  it("starts its time only once a host armed it, and only once", () => {
    jest.useFakeTimers();
    const screen = host();
    const id = show({ title: "Saved", tone: "success" });
    act(() => {
      jest.advanceTimersByTime(10_000);
    });
    expect(screen.result.current?.id).toBe(id);
    act(() => {
      armToast(id);
      jest.advanceTimersByTime(2000);
      armToast(id);
      jest.advanceTimersByTime(700);
    });
    expect(screen.result.current).toBeNull();
  });

  it("never arms or hides a toast that another one replaced", () => {
    jest.useFakeTimers();
    const screen = host();
    const first = show({ title: "First", tone: "success" });
    act(() => {
      armToast(first);
    });
    const second = show({ title: "Second", tone: "error" });
    act(() => {
      armToast(first);
      jest.advanceTimersByTime(3000);
      dismissToast(first);
    });
    expect(screen.result.current?.id).toBe(second);
    act(() => {
      dismissToast(second);
    });
    expect(screen.result.current).toBeNull();
  });

  it("is shown only by the host mounted last, then by the one below it", () => {
    const screen = host();
    const sheet = host();
    show({ title: "Saved" });
    expect(screen.result.current).toBeNull();
    expect(sheet.result.current?.title).toBe("Saved");
    sheet.unmount();
    expect(screen.result.current?.title).toBe("Saved");
  });

  it("orders hosts mounted together by render order, so a nested sheet shows it", () => {
    function Host({ name, children }: { name: string; children?: ReactNode }) {
      const toast = useToastHost();
      return (
        <>
          <Text>{`${name}: ${toast?.title ?? "none"}`}</Text>
          {children}
        </>
      );
    }
    const view = render(
      <Host name="screen">
        <Host name="sheet" />
      </Host>,
    );
    show({ title: "Saved" });
    expect(view.getByText("screen: none")).toBeTruthy();
    expect(view.getByText("sheet: Saved")).toBeTruthy();
  });

  it("keeps a host's place when it re-renders", () => {
    const screen = host();
    const sheet = host();
    show({ title: "Saved" });
    screen.rerender({});
    expect(screen.result.current).toBeNull();
    expect(sheet.result.current?.title).toBe("Saved");
  });
});
