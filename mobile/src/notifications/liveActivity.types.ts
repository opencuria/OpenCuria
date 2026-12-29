import type { AgentActivitySnapshot } from "@opencuria/client/types/account";

/**
 * Where the app's native code reports the Live Activity it shows: the
 * activity's token goes to the push proxy, its handle to the server. It does
 * so in the background too, where no session exists (iOS).
 */
export interface ActivityDestination {
  deviceId: string;
  apiBaseUrl: string;
  proxyUrl: string;
  serverKey: string;
  environment: "sandbox" | "production";
}

/**
 * The display of running agents: one Live Activity on iOS, an ongoing
 * notification per account on Android. The native module (`opencuria-push`)
 * owns it: it starts, updates and ends it for the states given here and pushed
 * by the server.
 */
export interface LiveActivities {
  available: boolean;
  /** Android: the display is a notification and needs that permission. */
  isNotification: boolean;
  /** iOS 17.2 and later: the server can start it while the app is closed. */
  startsRemotely: boolean;
  /** Whether the user allows it in the system settings. */
  isAllowed(): Promise<boolean>;
  /** Show this registration's runs from now on. */
  configure(destination: ActivityDestination): Promise<void>;
  show(snapshot: AgentActivitySnapshot): Promise<void>;
  /** Take a registration's off the screen, and show none until `configure`. */
  stop(deviceId: string): Promise<void>;
  /** iOS 17.2 and later: the push-to-start token, now and when it changes. */
  onStartToken(listener: (token: string) => void): () => void;
}
