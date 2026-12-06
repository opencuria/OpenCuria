import type { Dispatch, SetStateAction } from "react";
import type { SettingsNavigation } from "./SettingsContext";

/**
 * The page stack moves of a settings sheet over its path state: push (a
 * page already on top stays once), pop, replace the top, back to the root.
 */
export function pathStackMoves(
  setPath: Dispatch<SetStateAction<string[]>>,
): Pick<SettingsNavigation, "push" | "pop" | "replace" | "popToRoot"> {
  return {
    push: (next) => {
      setPath((current) =>
        current[current.length - 1] === next ? current : [...current, next],
      );
    },
    pop: () => {
      setPath((current) => current.slice(0, -1));
    },
    replace: (next) => {
      setPath((current) => [...current.slice(0, -1), next]);
    },
    popToRoot: () => {
      setPath([]);
    },
  };
}
