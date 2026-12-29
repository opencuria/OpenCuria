import type { ExpoConfig, ConfigContext } from "expo/config";

/**
 * The only route for push notifications and Live Activities. It holds this
 * app's APNs/FCM credentials and relays end-to-end encrypted messages; servers
 * must set the same PUSH_PROXY_URL. Builds with their own bundle IDs and
 * credentials need their own proxy (push-proxy/README.md).
 */
const PUSH_PROXY_URL = "https://push.opencuria.dev";

/** The app variant: development builds install next to the store app. */
interface Variant {
  development: boolean;
  bundleIdentifier: string;
  /**
   * Shared by the app, its widget and notification service extensions; the
   * push decryption keys live in this group's keychain.
   */
  groupIdentifier: string;
}

function variant(): Variant {
  const development = process.env["APP_VARIANT"] === "development";
  const bundleIdentifier = development
    ? "com.opencuria.mobile.dev"
    : "com.opencuria.mobile";
  return {
    development,
    bundleIdentifier,
    groupIdentifier: `group.${bundleIdentifier}`,
  };
}

function apnsEnvironment({ development }: Variant): string {
  if (process.env["APNS_ENVIRONMENT"] === "production") return "production";
  return development ? "development" : "production";
}

function ios(app: Variant): NonNullable<ExpoConfig["ios"]> {
  return {
    // iOS 18+ home screen appearances; dark keeps its alpha for the system
    // backdrop, tinted is grayscale on black.
    icon: {
      light: "./assets/icon.png",
      dark: "./assets/icon-dark.png",
      tinted: "./assets/icon-tinted.png",
    },
    bundleIdentifier: app.bundleIdentifier,
    // iPhone only for the App Store launch: iPad would need its own screenshots
    // and layout review. iPads still run the iPhone app; adding iPad later is
    // possible, removing it after release is not.
    supportsTablet: false,
    entitlements: { "aps-environment": apnsEnvironment(app) },
    infoPlist: {
      // Camera, photo library and microphone strings come from the
      // expo-image-picker plugin below. Apps agents publish run inside
      // OpenCuria (like Expo Go) and may ask for these when opened.
      // The share sheet of chat images and workspace files offers
      // "Save Image", which iOS refuses to run without this string.
      NSPhotoLibraryAddUsageDescription:
        "Save images you share from OpenCuria to your photo library.",
      NSLocationWhenInUseUsageDescription:
        "Share your location with apps you open in OpenCuria.",
      NSCalendarsUsageDescription:
        "Let apps you open in OpenCuria use your calendars.",
      NSCalendarsFullAccessUsageDescription:
        "Let apps you open in OpenCuria use your calendars.",
      NSRemindersUsageDescription:
        "Let apps you open in OpenCuria use your reminders.",
      NSRemindersFullAccessUsageDescription:
        "Let apps you open in OpenCuria use your reminders.",
      NSFaceIDUsageDescription:
        "Let apps you open in OpenCuria confirm it is you.",
      NSMotionUsageDescription:
        "Let apps you open in OpenCuria use motion and fitness data.",
      // Standard HTTPS and platform crypto only; skips the export prompt.
      ITSAppUsesNonExemptEncryption: false,
      // HTTP is limited to local-network hosts (unqualified, .local, IPs).
      NSAppTransportSecurity: { NSAllowsLocalNetworking: true },
    },
  };
}

function android(app: Variant): NonNullable<ExpoConfig["android"]> {
  const googleServicesFile = process.env["GOOGLE_SERVICES_JSON"];
  return {
    ...(googleServicesFile ? { googleServicesFile } : {}),
    package: app.bundleIdentifier,
    // The mark stays inside the 66dp safe zone of the 108dp canvas;
    // monochrome feeds Android 13+ themed icons.
    adaptiveIcon: {
      foregroundImage: "./assets/adaptive-icon.png",
      // Flat, like the iOS icon background in brand/opencuria-app-icon.svg.
      backgroundColor: "#0B0A14",
      monochromeImage: "./assets/adaptive-icon-monochrome.png",
    },
    // Camera for chat photos; the rest for apps agents publish, which run
    // inside OpenCuria and request them at runtime like in Expo Go.
    // Microphone and location come from expo-image-picker and expo-location.
    permissions: ["CAMERA", "READ_CALENDAR", "WRITE_CALENDAR"],
  };
}

/**
 * Maps in published apps: Android needs a Google Maps key at build time,
 * otherwise maps stay blank (the SDK aborts without any key).
 */
function googleMapsKey(): string {
  const key = process.env["GOOGLE_MAPS_ANDROID_API_KEY"];
  return key === undefined || key === "" ? "unconfigured" : key;
}

const widgets = [
  {
    // Layout: src/widgets/AppsWidgetLayout.tsx.
    name: "OpenCuriaApps",
    displayName: "Apps",
    description: "Open your apps from the Home Screen.",
    ios: {
      supportedFamilies: [
        "systemSmall",
        "systemMedium",
        "systemLarge",
        "systemExtraLarge",
      ],
      // The icon grid sets its own margins, like the home screen.
      contentMarginsDisabled: true,
    },
    // Android draws its own (modules/opencuria-app-runtime).
    android: null,
  },
];

function plugins({
  groupIdentifier,
}: Variant): NonNullable<ExpoConfig["plugins"]> {
  return [
    // First: Expo runs Xcode mods in reverse order, so it sees the widget target.
    "./plugins/withExtensionVersions",
    // Before expo-widgets, so its mods run after the widget target exists.
    ["./plugins/withNotificationServiceExtension", { groupIdentifier }],
    "expo-router",
    "expo-secure-store",
    [
      "expo-notifications",
      {
        defaultChannel: "agent-activity",
        icon: "./assets/notification-icon.png",
        color: "#534AB7",
      },
    ],
    [
      "expo-widgets",
      {
        groupIdentifier,
        enablePushNotifications: true,
        // A finished run reaches the Live Activity as fast as its alert.
        frequentUpdates: true,
        widgets,
      },
    ],
    [
      "expo-image-picker",
      {
        photosPermission:
          "Choose photos to share with your OpenCuria agent or an app you open in OpenCuria.",
        cameraPermission:
          "Take photos for your OpenCuria conversation or an app you open in OpenCuria.",
        microphonePermission:
          "Dictate messages to your OpenCuria agent and record audio in apps you open in OpenCuria.",
      },
    ],
    [
      "expo-build-properties",
      {
        // Android cannot scope cleartext to IP ranges; normalizeServerUrl only
        // accepts http:// for local-network hosts, public hosts need https://.
        android: { usesCleartextTraffic: true },
        // Build every Expo module from source: the app runtime needs the
        // patched expo-modules-core (patches/), and a precompiled module next
        // to a source-built core links frameworks the app does not contain,
        // so iOS kills the app at launch (ExpoCameraBarcodeScanning did).
        ios: { usePrecompiledModules: false },
      },
    ],
    ["react-native-maps", { androidGoogleMapsApiKey: googleMapsKey() }],
  ];
}

/** Native configuration is generated by Expo; never embed API credentials here. */
export default ({ config }: ConfigContext): ExpoConfig => {
  const app = variant();
  return {
    ...config,
    name: app.development ? "OpenCuria Dev" : "OpenCuria",
    slug: "opencuria",
    version: "1.0.0",
    scheme: "opencuria",
    orientation: "default",
    userInterfaceStyle: "automatic",
    // Builds ship whole: no over-the-air updates (expo-updates is not installed).
    updates: { enabled: false },
    // Rendered from brand/opencuria-app-icon.svg; also the pre-adaptive Android icon.
    icon: "./assets/icon.png",
    ios: ios(app),
    android: android(app),
    plugins: plugins(app),
    experiments: { typedRoutes: true },
    extra: {
      eas: { projectId: "0b5e3cf0-67d2-4a79-9d66-c482ca4b6873" },
      pushProxyUrl: PUSH_PROXY_URL,
      // The release this build belongs to; the app compares it with the server's.
      opencuriaVersion: process.env["OPENCURIA_VERSION"] ?? "0.0-local",
    },
  };
};
