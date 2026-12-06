import type { ExpoConfig } from "expo/config";
import type { XcodeProject } from "xcode";

/** Copies the app's version numbers into every app extension at build time. */
declare function withExtensionVersions(config: ExpoConfig): ExpoConfig;
export default withExtensionVersions;

/** Name of the build phase that copies the versions. */
export declare const PHASE_NAME: string;

/** Adds the phase to each extension of the app target; returns their names. */
export declare function addExtensionVersionPhases(
  project: XcodeProject,
  appTargetName: string,
): string[];
