import { describe, expect, it } from "vitest";
import type { XcodeProject } from "xcode";
import {
  dig,
  pbxObject,
  pbxObjects,
  pluginModule,
  records,
  xcodeProject,
} from "./xcodeProject.fixtures";

/** The exports of withExtensionVersions.js this test uses. */
interface ExtensionVersions {
  PHASE_NAME: string;
  addExtensionVersionPhases: (
    project: XcodeProject,
    appTarget: string,
  ) => string[];
}

function isExtensionVersions(value: unknown): value is ExtensionVersions {
  return (
    typeof value === "function" &&
    typeof Reflect.get(value, "PHASE_NAME") === "string" &&
    typeof Reflect.get(value, "addExtensionVersionPhases") === "function"
  );
}

const plugin = pluginModule("./withExtensionVersions.js");
if (!isExtensionVersions(plugin))
  throw new Error("withExtensionVersions.js lacks its exports");
const { addExtensionVersionPhases, PHASE_NAME } = plugin;

interface Target {
  name: string;
  productType: string;
  buildConfigurationList: string;
  buildPhases: { comment: string }[];
}

/** An Xcode project as expo prebuild leaves it: the app and the widget extension. */
function project(appInfoPlist: string | null = "OpenCuria/Info.plist") {
  const target = (name: string, type: string, list: string): Target => ({
    name,
    productType: `"com.apple.product-type.${type}"`,
    buildConfigurationList: list,
    buildPhases: [],
  });
  const config = (name: string, buildSettings: Record<string, string>) => ({
    isa: "XCBuildConfiguration",
    name,
    buildSettings,
  });
  const appSettings = appInfoPlist ? { INFOPLIST_FILE: appInfoPlist } : {};
  return xcodeProject({
    PBXNativeTarget: {
      APP: target("OpenCuria", "application", "APP_LIST"),
      APP_comment: "OpenCuria",
      WIDGET: target("ExpoWidgetsTarget", "app-extension", "WIDGET_LIST"),
      WIDGET_comment: "ExpoWidgetsTarget",
    },
    XCConfigurationList: {
      APP_LIST: {
        buildConfigurations: [{ value: "APP_DEBUG" }, { value: "APP_RELEASE" }],
      },
      WIDGET_LIST: {
        buildConfigurations: [
          { value: "WIDGET_DEBUG" },
          { value: "WIDGET_RELEASE" },
        ],
      },
    },
    XCBuildConfiguration: {
      APP_DEBUG: config("Debug", { ...appSettings }),
      APP_RELEASE: config("Release", { ...appSettings }),
      WIDGET_DEBUG: config("Debug", { CURRENT_PROJECT_VERSION: '"1"' }),
      WIDGET_RELEASE: config("Release", { CURRENT_PROJECT_VERSION: '"1"' }),
    },
  });
}

const phasesOf = (p: XcodeProject, key: string) =>
  records(pbxObject(p, "PBXNativeTarget", key)["buildPhases"]).filter(
    (phase) => phase["comment"] === PHASE_NAME,
  );
const scriptOf = (p: XcodeProject) =>
  pbxObjects(p, "PBXShellScriptBuildPhase")[0]?.["shellScript"];
const sandboxing = (p: XcodeProject, configuration: string) =>
  dig(
    pbxObject(p, "XCBuildConfiguration", configuration),
    "buildSettings",
    "ENABLE_USER_SCRIPT_SANDBOXING",
  );

describe("addExtensionVersionPhases", () => {
  it("copies the app's versions into each extension, last and outside the sandbox", () => {
    const p = project();

    expect(addExtensionVersionPhases(p, "OpenCuria")).toEqual([
      "ExpoWidgetsTarget",
    ]);

    expect(phasesOf(p, "WIDGET")).toHaveLength(1);
    expect(phasesOf(p, "APP")).toHaveLength(0);
    expect(scriptOf(p)).toContain(
      'app_plist=\\"${SRCROOT}/OpenCuria/Info.plist\\"',
    );
    expect(scriptOf(p)).toContain("CFBundleVersion CFBundleShortVersionString");
    expect(sandboxing(p, "WIDGET_RELEASE")).toBe("NO");
    expect(sandboxing(p, "APP_RELEASE")).toBeUndefined();
  });

  it("adds the phase once across repeated prebuilds", () => {
    const p = project();
    addExtensionVersionPhases(p, "OpenCuria");
    addExtensionVersionPhases(p, "OpenCuria");

    expect(phasesOf(p, "WIDGET")).toHaveLength(1);
  });

  it("evaluates build settings in the app's Info.plist path for the shell", () => {
    const p = project('"$(SRCROOT)/OpenCuria/Info.plist"');
    addExtensionVersionPhases(p, "OpenCuria");

    expect(scriptOf(p)).toContain(
      'app_plist=\\"${SRCROOT}/OpenCuria/Info.plist\\"',
    );
  });

  it("changes nothing without the app target or its Info.plist", () => {
    const unknown = project();
    expect(addExtensionVersionPhases(unknown, "Other")).toEqual([]);
    expect(phasesOf(unknown, "WIDGET")).toHaveLength(0);

    const withoutPlist = project(null);
    expect(addExtensionVersionPhases(withoutPlist, "OpenCuria")).toEqual([]);
    expect(phasesOf(withoutPlist, "WIDGET")).toHaveLength(0);
  });
});
