import { Platform } from "react-native";
import { Directory, Paths } from "expo-file-system";
import { isAppsWidgetAvailable, updateAppsWidget } from "../apps/appRuntime";
import type { AppsWidgetTarget } from "./appsWidget.types";

/** Android draws the widget natively (`modules/opencuria-app-runtime`). */
export const appsWidget: AppsWidgetTarget = {
  available: Platform.OS === "android" && isAppsWidgetAvailable(),
  // The widget runs in OpenCuria's process and reads its files directly.
  iconDirectory: () =>
    Promise.resolve(new Directory(Paths.document, "opencuria-widget-icons")),
  publish: (snapshot) => updateAppsWidget(JSON.stringify(snapshot)),
};
