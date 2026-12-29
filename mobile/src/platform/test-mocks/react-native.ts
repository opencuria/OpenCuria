/**
 * The parts of React Native that modules without a screen use. Tests change
 * `appState` to move the app between foreground and background.
 */
type AppStateStatus = "active" | "background" | "inactive";

const listeners = new Set<(state: AppStateStatus) => void>();

export const AppState = {
  currentState: "active" as AppStateStatus,
  addEventListener: (
    _event: "change",
    listener: (state: AppStateStatus) => void,
  ) => {
    listeners.add(listener);
    return { remove: () => listeners.delete(listener) };
  },
};

/** The system moves the app to `state`. */
export function moveApp(state: AppStateStatus): void {
  AppState.currentState = state;
  for (const listener of [...listeners]) listener(state);
}
