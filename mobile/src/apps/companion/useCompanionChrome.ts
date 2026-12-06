/** The companion's sheet state, native layer, menu triggers and back handling. */
import { useCallback, useEffect, useState } from "react";
import { BackHandler, Platform } from "react-native";
import { KeyboardController } from "react-native-keyboard-controller";
import type { SheetDetent } from "./CompanionSheet";
import {
  DEFAULT_MENU_TRIGGERS,
  closeOpenAppFromCompanion,
  companionReady,
  menuTriggers,
  onCompanionOpen,
  reloadOpenApp,
  setCompanionTouchMode,
  setMenuTrigger,
  type CompanionMenuTrigger,
  type CompanionMenuTriggers,
  type CompanionRegion,
} from "./companionNative";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import type { SheetPageMenu } from "../../ui/SheetStack.types";

/** The navigation bar before its first measurement. */
const DEFAULT_BAR_HEIGHT = Platform.OS === "ios" ? 44 : 60;
const TRIGGERS: {
  id: CompanionMenuTrigger;
  title: string;
  symbol: string;
}[] = [
  {
    id: "shake",
    title: "Open by shaking",
    symbol: "iphone.radiowaves.left.and.right",
  },
  {
    id: "threeFingerPress",
    title: "Open with a three-finger hold",
    symbol: "hand.raised",
  },
  { id: "button", title: "Show the menu button", symbol: "circle.circle" },
];

/** Opens and closes the companion's sheet, as the native triggers ask. */
export function useCompanionSheet(initiallyOpen: boolean) {
  const [open, setOpen] = useState(initiallyOpen);
  /** Open, or still sliding away. */
  const [shown, setShown] = useState(initiallyOpen);
  const [detent, setDetent] = useState<SheetDetent>("half");
  useEffect(() => {
    companionReady();
    const subscription = onCompanionOpen(() => {
      setDetent("half");
      setShown(true);
      setOpen(true);
    });
    return () => {
      subscription.remove();
    };
  }, []);
  const show = useCallback(() => {
    setShown(true);
    setOpen(true);
  }, []);
  const hide = useCallback(() => {
    void KeyboardController.dismiss().catch(() => undefined);
    setOpen(false);
  }, []);
  const hidden = useCallback(() => {
    setShown(false);
  }, []);
  /** The user dragged the sheet; the keyboard needs its full height. */
  const dragged = useCallback((next: SheetDetent) => {
    if (next === "half")
      void KeyboardController.dismiss().catch(() => undefined);
    setDetent(next);
  }, []);
  /** The drag area below the grabber follows the measured bar. */
  const [barHeight, setBarHeight] = useState(DEFAULT_BAR_HEIGHT);
  return {
    open,
    shown,
    detent,
    setDetent,
    dragged,
    show,
    hide,
    hidden,
    barHeight,
    setBarHeight,
  };
}

/** The ways that open the companion, as the device keeps them. */
export function useMenuTriggers(): {
  value: CompanionMenuTriggers;
  set: (triggers: CompanionMenuTriggers) => void;
} {
  const [value, set] = useState(DEFAULT_MENU_TRIGGERS);
  useEffect(() => {
    let alive = true;
    void menuTriggers().then((loaded) => {
      if (alive) set(loaded);
    });
    return () => {
      alive = false;
    };
  }, []);
  return { value, set };
}

/** Gives the native layer the touches the companion takes. */
function applyTouchMode(
  sheetShown: boolean,
  mode: "use" | "point" | null,
  region: CompanionRegion | null,
): void {
  if (sheetShown) setCompanionTouchMode("all");
  else if (mode === "point" && region) setCompanionTouchMode("all", [region]);
  else if (mode === "use" && region) setCompanionTouchMode("regions", [region]);
  else setCompanionTouchMode("none");
}

/** A region from its edges, when all of them are known. */
function regionOf(edges: (number | undefined)[]): CompanionRegion | null {
  const [x, y, width, height] = edges;
  if (x === undefined || y === undefined) return null;
  if (width === undefined || height === undefined) return null;
  return [x, y, width, height];
}

/** Which touches the native layer gives the companion. */
export function useCompanionLayer(
  sheetShown: boolean,
  recording: { mode: "use" | "point"; region: CompanionRegion } | null,
): void {
  const mode = recording?.mode ?? null;
  // The region's numbers, so a new array with the same edges changes nothing.
  const [x, y, width, height] = recording?.region ?? [];
  useEffect(() => {
    applyTouchMode(sheetShown, mode, regionOf([x, y, width, height]));
  }, [sheetShown, mode, x, y, width, height]);
}

/** Android Back while the companion takes touches: `handler` returns true. */
export function useBackClose(handler: (() => boolean) | null): void {
  useEffect(() => {
    if (!handler) return;
    const subscription = BackHandler.addEventListener(
      "hardwareBackPress",
      handler,
    );
    return () => {
      subscription.remove();
    };
  }, [handler]);
}

/**
 * Chat actions, Reload and Close app, and the ways that open the companion,
 * as groups of the overflow menu.
 */
export function appMenu({
  triggers,
  onTriggers,
  chatActions = [],
  onChatAction = () => undefined,
  onReload,
}: {
  triggers: CompanionMenuTriggers;
  onTriggers: (triggers: CompanionMenuTriggers) => void;
  chatActions?: NativeMenuAction[];
  onChatAction?: (id: string) => void;
  onReload: () => void;
}): SheetPageMenu {
  const enabled = TRIGGERS.filter((item) => triggers[item.id]).length;
  return {
    label: "More",
    testID: "companion-menu",
    sections: [
      { id: "chat", actions: chatActions },
      {
        id: "app",
        actions: [
          { id: "reload", title: "Reload app", symbol: "arrow.clockwise" },
          { id: "close", title: "Close app", symbol: "xmark.circle" },
        ],
      },
      {
        id: "triggers",
        actions: TRIGGERS.map((item) => ({
          id: `trigger:${item.id}`,
          title: item.title,
          symbol: item.symbol,
          selected: triggers[item.id],
          // The last way stays on, so the companion can always be opened.
          disabled: triggers[item.id] && enabled === 1,
        })),
      },
    ],
    onSelect: (id) => {
      if (id === "reload") {
        // The app starts over in view.
        onReload();
        void reloadOpenApp();
      } else if (id === "close") void closeOpenAppFromCompanion();
      else if (id.startsWith("trigger:")) {
        const trigger = id.slice("trigger:".length) as CompanionMenuTrigger;
        void setMenuTrigger(trigger, !triggers[trigger]).then(onTriggers);
      } else onChatAction(id);
    },
  };
}
