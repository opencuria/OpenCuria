const fs = require("fs");
const path = require("path");
const plist = require("@expo/plist").default;
const { withDangerousMod, withXcodeProject } = require("expo/config-plugins");

const TARGET = "OpenCuriaNotificationService";
const MODULE = path.join(__dirname, "..", "modules", "opencuria-push");
const CRYPTO = path.join(MODULE, "ios", "Shared", "OpenCuriaPushCrypto.swift");
/** Sources of the notification service extension. */
const SOURCES = [
  path.join(MODULE, "extension", "NotificationService.swift"),
  CRYPTO,
];
// expo-widgets' extension; it also shows the app's own Live Activity, which
// decrypts pushed states.
const WIDGET_TARGET = "ExpoWidgetsTarget";
const WIDGET_SOURCES = [
  CRYPTO,
  path.join(MODULE, "ios", "Shared", "OpenCuriaActivityKeys.swift"),
  path.join(MODULE, "ios", "Shared", "AgentActivityState.swift"),
  path.join(MODULE, "extension", "AgentActivityWidget.swift"),
  path.join(MODULE, "extension", "AgentActivityViews.swift"),
];
const names = (sources) => sources.map((source) => path.basename(source));

const unquote = (value) =>
  typeof value === "string" ? value.replace(/^"(.*)"$/, "$1") : value;

function infoPlist({ groupIdentifier, version, buildNumber }) {
  return plist.build({
    CFBundleDevelopmentRegion: "$(DEVELOPMENT_LANGUAGE)",
    CFBundleDisplayName: TARGET,
    CFBundleExecutable: "$(EXECUTABLE_NAME)",
    CFBundleIdentifier: "$(PRODUCT_BUNDLE_IDENTIFIER)",
    CFBundleInfoDictionaryVersion: "6.0",
    CFBundleName: "$(PRODUCT_NAME)",
    CFBundlePackageType: "$(PRODUCT_BUNDLE_PACKAGE_TYPE)",
    CFBundleShortVersionString: version,
    CFBundleVersion: buildNumber,
    // Read by OpenCuriaPushCrypto.swift to find the shared keychain.
    ExpoWidgetsAppGroupIdentifier: groupIdentifier,
    NSExtension: {
      NSExtensionPointIdentifier: "com.apple.usernotifications.service",
      NSExtensionPrincipalClass: "$(PRODUCT_MODULE_NAME).NotificationService",
    },
  });
}

function copyInto(directory, sources) {
  for (const source of sources) {
    fs.copyFileSync(source, path.join(directory, path.basename(source)));
  }
}

/**
 * Puts the app's Live Activity in the place of expo-widgets' own, which draws
 * JavaScript layouts.
 * @param {string} source The widget bundle expo-widgets generates.
 */
function withAgentActivity(source) {
  const generated = /\bWidgetLiveActivity\(\)/g;
  if (source.match(generated)?.length !== 1) {
    throw new Error(
      "expo-widgets generated an unknown widget bundle: update withNotificationServiceExtension.",
    );
  }
  return source.replace(generated, "AgentActivityWidget()");
}

/** Writes both extensions' sources. */
const withExtensionFiles = (config, { groupIdentifier }) =>
  withDangerousMod(config, [
    "ios",
    async (config) => {
      const root = config.modRequest.platformProjectRoot;
      const directory = path.join(root, TARGET);
      fs.mkdirSync(directory, { recursive: true });
      copyInto(directory, SOURCES);
      fs.writeFileSync(
        path.join(directory, "Info.plist"),
        infoPlist({
          groupIdentifier,
          version: config.ios?.version ?? config.version ?? "1.0",
          buildNumber: config.ios?.buildNumber ?? "1",
        }),
      );
      fs.writeFileSync(
        path.join(directory, `${TARGET}.entitlements`),
        plist.build({
          "com.apple.security.application-groups": [groupIdentifier],
        }),
      );
      const widget = path.join(root, WIDGET_TARGET);
      if (!fs.existsSync(widget)) {
        throw new Error(
          `${WIDGET_TARGET} is missing: list withNotificationServiceExtension before expo-widgets.`,
        );
      }
      copyInto(widget, WIDGET_SOURCES);
      const bundle = path.join(widget, "index.swift");
      fs.writeFileSync(
        bundle,
        withAgentActivity(fs.readFileSync(bundle, "utf8")),
      );
      return config;
    },
  ]);

/**
 * Adds `fileName` (already in the target's folder) to a target's group and
 * Sources phase. The xcode library reuses any file reference with the same
 * path, which would point the widget at the extension's copy, so the
 * reference is created here. Idempotent.
 */
function addSourceToTarget(project, targetName, fileName) {
  const targetKey = project.findTargetKey(targetName);
  const groupKey = project.findPBXGroupKey({ name: targetName });
  if (!targetKey || !groupKey) {
    throw new Error(`Xcode target or group ${targetName} not found`);
  }
  const group = project.getPBXGroupByKey(groupKey);
  if (group.children.some((child) => unquote(child.comment) === fileName)) {
    return;
  }
  const objects = project.hash.project.objects;
  const fileRef = project.generateUuid();
  const buildFile = project.generateUuid();
  objects.PBXFileReference[fileRef] = {
    isa: "PBXFileReference",
    lastKnownFileType: "sourcecode.swift",
    path: fileName,
    sourceTree: '"<group>"',
  };
  objects.PBXFileReference[`${fileRef}_comment`] = fileName;
  objects.PBXBuildFile[buildFile] = {
    isa: "PBXBuildFile",
    fileRef,
    fileRef_comment: fileName,
  };
  objects.PBXBuildFile[`${buildFile}_comment`] = `${fileName} in Sources`;
  group.children.push({ value: fileRef, comment: fileName });
  project
    .pbxSourcesBuildPhaseObj(targetKey)
    .files.push({ value: buildFile, comment: `${fileName} in Sources` });
}

/** Build settings of the extension, following the app's versions and team. */
function extensionBuildSettings(config) {
  const ios = config.ios ?? {};
  return {
    INFOPLIST_FILE: `${TARGET}/Info.plist`,
    CODE_SIGN_ENTITLEMENTS: `${TARGET}/${TARGET}.entitlements`,
    CODE_SIGN_STYLE: "Automatic",
    IPHONEOS_DEPLOYMENT_TARGET: ios.deploymentTarget ?? "16.4",
    TARGETED_DEVICE_FAMILY: '"1,2"',
    SWIFT_VERSION: "5.0",
    MARKETING_VERSION: `"${ios.version ?? config.version ?? "1.0"}"`,
    CURRENT_PROJECT_VERSION: `"${ios.buildNumber ?? "1"}"`,
    APPLICATION_EXTENSION_API_ONLY: "YES",
    ...(ios.appleTeamId ? { DEVELOPMENT_TEAM: ios.appleTeamId } : {}),
  };
}

/** The extension target with its group, build phases and settings. */
function addExtensionTarget(project, bundleIdentifier, buildSettings) {
  const objects = project.hash.project.objects;
  objects.PBXTargetDependency = objects.PBXTargetDependency ?? {};
  objects.PBXContainerItemProxy = objects.PBXContainerItemProxy ?? {};
  // Info.plist stays out of the group: the widget's has the same path.
  const group = project.addPbxGroup(
    [...names(SOURCES), `${TARGET}.entitlements`],
    TARGET,
    TARGET,
  );
  const mainGroup = project.getFirstProject().firstProject.mainGroup;
  project.addToPbxGroup(group.uuid, mainGroup);
  const target = project.addTarget(
    TARGET,
    "app_extension",
    TARGET,
    bundleIdentifier,
  );
  const phases = [
    [names(SOURCES), "PBXSourcesBuildPhase", "Sources"],
    [[], "PBXResourcesBuildPhase", "Resources"],
    [[], "PBXFrameworksBuildPhase", "Frameworks"],
  ];
  for (const [files, type, name] of phases)
    project.addBuildPhase(files, type, name, target.uuid);
  const configurations = project.pbxXCBuildConfigurationSection();
  const list =
    project.pbxXCConfigurationList()[
      target.pbxNativeTarget.buildConfigurationList
    ];
  for (const { value } of list.buildConfigurations)
    Object.assign(configurations[value].buildSettings, buildSettings);
}

/** Adds the extension target (embedded in the app) and the widget's sources. */
const withExtensionTarget = (config) =>
  withXcodeProject(config, (config) => {
    const project = config.modResults;
    if (!project.pbxTargetByName(TARGET))
      addExtensionTarget(
        project,
        `${config.ios.bundleIdentifier}.NotificationService`,
        extensionBuildSettings(config),
      );
    for (const name of names(WIDGET_SOURCES))
      addSourceToTarget(project, WIDGET_TARGET, name);
    return config;
  });

/** `value[key]` when it is an object, else a new empty one. */
function section(value, key) {
  const child = value?.[key];
  return child && typeof child === "object" ? child : {};
}

/** EAS signs every extension; this one shares the app group's keychain. */
function withEasExtension(config, { groupIdentifier }) {
  const extra = section(config, "extra");
  const eas = section(extra, "eas");
  const build = section(eas, "build");
  const experimental = section(build, "experimental");
  const ios = section(experimental, "ios");
  const extensions = (ios.appExtensions ?? []).filter(
    (extension) => extension.targetName !== TARGET,
  );
  const extension = {
    targetName: TARGET,
    bundleIdentifier: `${config.ios.bundleIdentifier}.NotificationService`,
    entitlements: {
      "com.apple.security.application-groups": [groupIdentifier],
    },
  };
  config.extra = {
    ...extra,
    eas: {
      ...eas,
      build: {
        ...build,
        experimental: {
          ...experimental,
          ios: { ...ios, appExtensions: [...extensions, extension] },
        },
      },
    },
  };
  return config;
}

/**
 * iOS notification service extension that decrypts push proxy messages, and
 * the app's Live Activity (modules/opencuria-push). List it before
 * expo-widgets: Expo runs these mods after the widget extension exists, which
 * the Live Activity becomes part of.
 */
const withNotificationServiceExtension = (config, props) => {
  if (!props?.groupIdentifier) {
    throw new Error("withNotificationServiceExtension needs a groupIdentifier");
  }
  if (!config.ios?.bundleIdentifier) {
    throw new Error(
      "withNotificationServiceExtension needs ios.bundleIdentifier",
    );
  }
  config = withEasExtension(config, props);
  config = withExtensionFiles(config, props);
  return withExtensionTarget(config);
};

module.exports = withNotificationServiceExtension;
module.exports.addSourceToTarget = addSourceToTarget;
module.exports.withAgentActivity = withAgentActivity;
module.exports.TARGET = TARGET;
