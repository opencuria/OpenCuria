import type { Directory } from "expo-file-system";
import type { AppsWidgetSnapshot } from "./appsWidgetSnapshot";

/** The home screen widget of the platform. */
export interface AppsWidgetTarget {
  /** Whether this build has the widget. */
  available: boolean;
  /** Where widget icons go: a directory the widget can read. */
  iconDirectory(): Promise<Directory | null>;
  publish(snapshot: AppsWidgetSnapshot): Promise<void>;
}
