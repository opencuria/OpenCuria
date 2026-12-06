import type { ExpoConfig } from "expo/config";
import type { XcodeProject } from "xcode";

/** Adds the notification service extension that decrypts pushes. */
declare function withNotificationServiceExtension(
  config: ExpoConfig,
  props: { groupIdentifier?: string },
): ExpoConfig;
export default withNotificationServiceExtension;

/** Name of the extension target. */
export declare const TARGET: string;

/** Gives a target its own reference to a source file of the extension. */
export declare function addSourceToTarget(
  project: XcodeProject,
  targetName: string,
  fileName: string,
): void;
