import { BackHandler } from "react-native";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import { KeyboardController } from "react-native-keyboard-controller";
import type { CompanionMenuTriggers, CompanionRegion } from "./companionNative";
import {
  appMenu,
  useBackClose,
  useCompanionLayer,
  useCompanionSheet,
  useMenuTriggers,
} from "./useCompanionChrome";

/** The ways the device keeps on. */
const mockKept: CompanionMenuTriggers = {
  shake: true,
  threeFingerPress: false,
  button: true,
};
const mockNative = {
  ready: jest.fn(),
  openListeners: new Set<() => void>(),
  touchModes: [] as unknown[][],
  reload: jest.fn(() => Promise.resolve()),
  close: jest.fn(() => Promise.resolve()),
  triggers: mockKept,
  setTrigger: jest.fn((trigger: string, on: boolean) =>
    Promise.resolve({ ...mockKept, [trigger]: on }),
  ),
};
jest.mock("./companionNative", () => ({
  DEFAULT_MENU_TRIGGERS: { shake: true, threeFingerPress: true, button: true },
  companionReady: () => {
    mockNative.ready();
  },
  onCompanionOpen: (listener: () => void) => {
    mockNative.openListeners.add(listener);
    return { remove: () => mockNative.openListeners.delete(listener) };
  },
  setCompanionTouchMode: (...args: unknown[]) => {
    mockNative.touchModes.push(args);
  },
  reloadOpenApp: () => mockNative.reload(),
  closeOpenAppFromCompanion: () => mockNative.close(),
  menuTriggers: () => Promise.resolve(mockNative.triggers),
  setMenuTrigger: (trigger: string, on: boolean) =>
    mockNative.setTrigger(trigger, on),
}));

beforeEach(() => {
  jest.clearAllMocks();
  mockNative.openListeners.clear();
  mockNative.touchModes.length = 0;
});

describe("useCompanionSheet", () => {
  it("tells native it is ready and opens half way when native asks", () => {
    const { result, unmount } = renderHook(() => useCompanionSheet(false));
    expect(mockNative.ready).toHaveBeenCalledTimes(1);
    expect(result.current.open).toBe(false);
    act(() => {
      result.current.setDetent("full");
    });
    act(() => {
      for (const listener of mockNative.openListeners) listener();
    });
    expect(result.current).toMatchObject({
      open: true,
      shown: true,
      detent: "half",
    });
    unmount();
    expect(mockNative.openListeners.size).toBe(0);
  });

  it("hides with the keyboard and stays shown until it slid away", () => {
    const dismiss = jest.spyOn(KeyboardController, "dismiss");
    const { result } = renderHook(() => useCompanionSheet(true));
    act(() => {
      result.current.hide();
    });
    expect(dismiss).toHaveBeenCalled();
    expect(result.current.open).toBe(false);
    expect(result.current.shown).toBe(true);
    act(() => {
      result.current.hidden();
    });
    expect(result.current.shown).toBe(false);
    act(() => {
      result.current.show();
    });
    expect(result.current.open && result.current.shown).toBe(true);
  });

  it("closes the keyboard when dragged down to half height", () => {
    const dismiss = jest.spyOn(KeyboardController, "dismiss");
    const { result } = renderHook(() => useCompanionSheet(true));
    act(() => {
      result.current.dragged("full");
    });
    expect(dismiss).not.toHaveBeenCalled();
    expect(result.current.detent).toBe("full");
    act(() => {
      result.current.dragged("half");
    });
    expect(dismiss).toHaveBeenCalledTimes(1);
    expect(result.current.detent).toBe("half");
  });
});

describe("useMenuTriggers", () => {
  it("starts with every way on and shows what the device keeps", async () => {
    const { result } = renderHook(() => useMenuTriggers());
    expect(result.current.value.threeFingerPress).toBe(true);
    await waitFor(() => {
      expect(result.current.value).toEqual(mockNative.triggers);
    });
  });
});

describe("useCompanionLayer", () => {
  const region: CompanionRegion = [0, 700, 390, 80];

  it("gives the companion the touches of its sheet, pointer mode or bar", () => {
    const hook = renderHook(
      (props: {
        sheet: boolean;
        recording: { mode: "use" | "point"; region: CompanionRegion } | null;
      }) => {
        useCompanionLayer(props.sheet, props.recording);
      },
      { initialProps: { sheet: true, recording: null } },
    );
    hook.rerender({ sheet: false, recording: { mode: "point", region } });
    hook.rerender({ sheet: false, recording: { mode: "use", region } });
    // The same edges in a new array change nothing.
    hook.rerender({
      sheet: false,
      recording: { mode: "use", region: [...region] },
    });
    hook.rerender({ sheet: false, recording: null });
    expect(mockNative.touchModes).toEqual([
      ["all"],
      ["all", [region]],
      ["regions", [region]],
      ["none"],
    ]);
  });
});

describe("useBackClose", () => {
  it("handles Android Back while a handler is given", () => {
    const remove = jest.fn();
    const add = jest
      .spyOn(BackHandler, "addEventListener")
      .mockReturnValue({ remove });
    const handler = () => true;
    const hook = renderHook(
      (props: { handler: (() => boolean) | null }) => {
        useBackClose(props.handler);
      },
      { initialProps: { handler: null } },
    );
    expect(add).not.toHaveBeenCalled();
    hook.rerender({ handler });
    expect(add).toHaveBeenCalledWith("hardwareBackPress", handler);
    hook.unmount();
    expect(remove).toHaveBeenCalledTimes(1);
  });
});

describe("appMenu", () => {
  const triggers: CompanionMenuTriggers = {
    shake: true,
    threeFingerPress: false,
    button: false,
  };

  it("groups chat actions, the app's commands and the ways to open it", () => {
    const menu = appMenu({
      triggers,
      onTriggers: jest.fn(),
      chatActions: [{ id: "rename", title: "Rename chat" }],
      onReload: jest.fn(),
    });
    expect(menu.sections.map(({ id }) => id)).toEqual([
      "chat",
      "app",
      "triggers",
    ]);
    const ways = menu.sections[2]?.actions ?? [];
    expect(
      ways.map(({ id, selected, disabled }) => [id, selected, disabled]),
    ).toEqual([
      // The last way that is on cannot be turned off.
      ["trigger:shake", true, true],
      ["trigger:threeFingerPress", false, false],
      ["trigger:button", false, false],
    ]);
  });

  it("reloads in view, closes the app and forwards chat actions", () => {
    const onReload = jest.fn();
    const onChatAction = jest.fn();
    const menu = appMenu({
      triggers,
      onTriggers: jest.fn(),
      onChatAction,
      onReload,
    });
    menu.onSelect("reload");
    menu.onSelect("close");
    menu.onSelect("rename");
    expect(onReload).toHaveBeenCalled();
    expect(mockNative.reload).toHaveBeenCalled();
    expect(mockNative.close).toHaveBeenCalled();
    expect(onChatAction).toHaveBeenCalledWith("rename");
  });

  it("switches a way and shows the device's new state", async () => {
    const onTriggers = jest.fn();
    const menu = appMenu({ triggers, onTriggers, onReload: jest.fn() });
    menu.onSelect("trigger:button");
    expect(mockNative.setTrigger).toHaveBeenCalledWith("button", true);
    menu.onSelect("trigger:shake");
    expect(mockNative.setTrigger).toHaveBeenLastCalledWith("shake", false);
    await waitFor(() => {
      expect(onTriggers).toHaveBeenCalledWith({
        ...mockNative.triggers,
        button: true,
      });
    });
  });
});
