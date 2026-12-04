import React, {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  AccessibilityInfo,
  Animated,
  Dimensions,
  Easing,
  View,
  type StyleProp,
  type ViewStyle,
} from "react-native";

import {
  armAnchor,
  claimAnchor,
  disarmAnchor,
  type PromptFlightAnchor,
} from "./promptFlightAnchor";

/**
 * A sent prompt flies out of the composer into the transcript, as in the
 * webapp (FLIP): once its row is laid out and shown, it rises from where the
 * composer is at that moment (`promptFlightAnchor`).
 */
/** A row waiting for its transcript longer than this just shows. */
const SHOW_AFTER_MS = 1200;
const FLIGHT_MS = 320;
const FLIGHT_MAX_MS = 560;

let reduceMotion = false;
void AccessibilityInfo.isReduceMotionEnabled()
  .then((enabled) => {
    reduceMotion = enabled;
  })
  .catch(() => undefined);
AccessibilityInfo.addEventListener("reduceMotionChanged", (enabled) => {
  reduceMotion = enabled;
});

/**
 * Whether the transcript shows its rows. A list that is still placing its
 * first rows keeps them hidden; a flight waits for it.
 */
export const TranscriptReadyContext = createContext(true);

/** Arm a flight from the composer that `anchor` locates. */
export function armPromptFlight(anchor: PromptFlightAnchor): void {
  if (reduceMotion) disarmAnchor();
  else armAnchor(anchor);
}

/** The row's flight: its opacity and offset, and whether it shows yet. */
interface Flight {
  opacity: Animated.Value;
  translateY: Animated.Value;
  /** The row shows: flying in, or at once. */
  shown: { current: boolean };
  fallback: { current: ReturnType<typeof setTimeout> | null };
}

/** The row has shown; the fallback is no longer needed. */
function settle(flight: Flight): void {
  flight.shown.current = true;
  if (flight.fallback.current) clearTimeout(flight.fallback.current);
}

function show(flight: Flight): void {
  settle(flight);
  flight.opacity.setValue(1);
}

/** Rises by `dy` points from the composer into the row's place. */
function fly(flight: Flight, dy: number): void {
  if (Math.abs(dy) < 1) {
    show(flight);
    return;
  }
  settle(flight);
  flight.translateY.setValue(dy);
  // The text leaves the composer: it shows from the first frame on.
  flight.opacity.setValue(0.35);
  Animated.parallel([
    Animated.timing(flight.opacity, {
      toValue: 1,
      duration: 90,
      useNativeDriver: true,
    }),
    Animated.timing(flight.translateY, {
      toValue: 0,
      duration: Math.min(
        FLIGHT_MAX_MS,
        Math.max(FLIGHT_MS, 260 + Math.abs(dy) / 3),
      ),
      easing: Easing.bezier(0.22, 1, 0.36, 1),
      useNativeDriver: true,
    }),
  ]).start();
}

/** Until the list places the row it sits far outside the window. */
function placed(y: number): boolean {
  const height = Dimensions.get("window").height;
  return y > -height && y < height * 2;
}

/**
 * Measures the composer and the row at once and flies, retrying for a few
 * frames while the row still waits for its place. Returns a cancel.
 */
function startFlight(
  flight: Flight,
  row: { readonly current: View | null },
  from: PromptFlightAnchor,
): () => void {
  let frame = 0;
  let attempts = 0;
  const measure = (): void => {
    const target = row.current;
    if (!target) {
      show(flight);
      return;
    }
    let composer: number | null | undefined;
    let own: number | undefined;
    const settled = () => {
      if (composer === undefined || own === undefined || flight.shown.current)
        return;
      if (composer === null) show(flight);
      else if (placed(own)) fly(flight, composer - own);
      else if (++attempts > 10) show(flight);
      else frame = requestAnimationFrame(measure);
    };
    from((y) => {
      composer = y;
      settled();
    });
    target.measureInWindow((_x, y) => {
      own = y;
      settled();
    });
  };
  // Measure once the transcript scrolled to its new end.
  frame = requestAnimationFrame(measure);
  return () => {
    cancelAnimationFrame(frame);
  };
}

/**
 * Row of a user message. A prompt just sent (`fly`) rises out of the
 * composer into its place. The decision is taken once, at mount, so the
 * server's copy replacing the prompt never restarts or cuts the flight.
 */
export function PromptFlight({
  fly: flies,
  flightKey,
  style,
  testID,
  children,
}: React.PropsWithChildren<{
  fly: boolean;
  flightKey: string;
  style?: StyleProp<ViewStyle>;
  testID?: string;
}>): React.JSX.Element {
  const ready = useContext(TranscriptReadyContext);
  const [from] = useState(() => (flies ? claimAnchor(flightKey) : null));
  const row = useRef<View>(null);
  const [opacity] = useState(() => new Animated.Value(from === null ? 1 : 0));
  const [translateY] = useState(() => new Animated.Value(0));
  const [laidOut, setLaidOut] = useState(false);
  const shown = useRef(false);
  const fallback = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (from === null) return;
    // Never leave a prompt hidden, whatever its transcript does.
    fallback.current = setTimeout(() => {
      shown.current = true;
      opacity.setValue(1);
    }, SHOW_AFTER_MS);
    return () => {
      if (fallback.current) clearTimeout(fallback.current);
    };
  }, [from, opacity]);

  useEffect(() => {
    if (from === null || !laidOut || !ready || shown.current) return;
    return startFlight({ opacity, translateY, shown, fallback }, row, from);
  }, [from, laidOut, opacity, ready, translateY]);

  return (
    <Animated.View
      ref={row}
      testID={testID}
      {...(from !== null && !laidOut
        ? {
            onLayout: () => {
              setLaidOut(true);
            },
          }
        : {})}
      style={[style, from !== null && { opacity, transform: [{ translateY }] }]}
    >
      {children}
    </Animated.View>
  );
}
