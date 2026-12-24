import { describe, expect, it } from "vitest";
import withNotificationServiceExtension, {
  addSourceToTarget,
  TARGET,
  withAgentActivity,
} from "./withNotificationServiceExtension.js";
import { dig, pbxObject, records, xcodeProject } from "./xcodeProject.fixtures";

/** The widget extension as expo-widgets leaves it, next to the service extension. */
function project() {
  return xcodeProject({
    PBXNativeTarget: {
      WIDGET: {
        name: "ExpoWidgetsTarget",
        buildPhases: [{ value: "SOURCES", comment: "Sources" }],
      },
      WIDGET_comment: "ExpoWidgetsTarget",
    },
    PBXSourcesBuildPhase: {
      SOURCES: { isa: "PBXSourcesBuildPhase", files: [] },
      SOURCES_comment: "Sources",
    },
    PBXGroup: {
      WIDGET_GROUP: {
        name: "ExpoWidgetsTarget",
        path: "ExpoWidgetsTarget",
        children: [],
      },
      WIDGET_GROUP_comment: "ExpoWidgetsTarget",
      NSE_GROUP: {
        name: TARGET,
        path: TARGET,
        children: [{ value: "NSE_FILE", comment: "OpenCuriaPushCrypto.swift" }],
      },
      NSE_GROUP_comment: TARGET,
    },
    PBXFileReference: {
      NSE_FILE: {
        isa: "PBXFileReference",
        path: "OpenCuriaPushCrypto.swift",
      },
      NSE_FILE_comment: "OpenCuriaPushCrypto.swift",
    },
    PBXBuildFile: {},
  });
}

describe("withNotificationServiceExtension", () => {
  it("gives the widget its own reference to the shared decryption code, once", () => {
    const p = project();
    addSourceToTarget(p, "ExpoWidgetsTarget", "OpenCuriaPushCrypto.swift");
    addSourceToTarget(p, "ExpoWidgetsTarget", "OpenCuriaPushCrypto.swift");
    const children = records(
      pbxObject(p, "PBXGroup", "WIDGET_GROUP")["children"],
    );
    expect(children).toHaveLength(1);
    const reference = String(children[0]?.["value"]);
    expect(reference).not.toBe("NSE_FILE");
    expect(pbxObject(p, "PBXFileReference", reference)).toMatchObject({
      path: "OpenCuriaPushCrypto.swift",
      sourceTree: '"<group>"',
    });
    const files = records(
      pbxObject(p, "PBXSourcesBuildPhase", "SOURCES")["files"],
    );
    expect(files).toHaveLength(1);
    const built = String(files[0]?.["value"]);
    expect(pbxObject(p, "PBXBuildFile", built)["fileRef"]).toBe(reference);
  });

  it("shows the app's Live Activity instead of expo-widgets' own", () => {
    const bundle = (last: string) => `import WidgetKit
@main
struct ExportWidgets0: WidgetBundle {
  var body: some Widget {
    OpenCuriaApps()
    ${last}
  }
}`;
    expect(withAgentActivity(bundle("WidgetLiveActivity()"))).toBe(
      bundle("AgentActivityWidget()"),
    );
    // An expo-widgets update must not bring its activity back unnoticed.
    expect(() => withAgentActivity(bundle("OtherActivity()"))).toThrow(
      /unknown widget bundle/,
    );
  });

  it("registers the extension with EAS in the shared app group", () => {
    const base = {
      name: "OpenCuria",
      slug: "opencuria",
      ios: { bundleIdentifier: "com.example.app" },
    };
    const props = { groupIdentifier: "group.com.example.app" };
    const config = withNotificationServiceExtension(
      withNotificationServiceExtension(base, props),
      props,
    );
    expect(
      dig(config.extra, "eas", "build", "experimental", "ios", "appExtensions"),
    ).toEqual([
      {
        targetName: TARGET,
        bundleIdentifier: "com.example.app.NotificationService",
        entitlements: {
          "com.apple.security.application-groups": ["group.com.example.app"],
        },
      },
    ]);
    expect(() => withNotificationServiceExtension(base, {})).toThrow(
      /groupIdentifier/,
    );
  });
});
