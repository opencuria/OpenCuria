interface Permission {
  granted: boolean;
  canAskAgain: boolean;
}
export const requestCameraPermissionsAsync = (): Promise<Permission> =>
  Promise.resolve({ granted: true, canAskAgain: true });
export const requestMediaLibraryPermissionsAsync = (): Promise<Permission> =>
  Promise.resolve({ granted: true, canAskAgain: true });
let nextResult: unknown = { canceled: true, assets: null };
export const __setNextResult = (result: unknown): void => {
  nextResult = result;
};
export const launchCameraAsync = (): Promise<unknown> =>
  Promise.resolve(nextResult);
export const launchImageLibraryAsync = (): Promise<unknown> =>
  Promise.resolve(nextResult);
