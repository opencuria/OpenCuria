import { requireOptionalNativeModule } from "expo";

/** `modules/opencuria-push`; builds before it had one lack this function. */
const native = requireOptionalNativeModule<{
  forgetAccounts?(): Promise<void>;
}>("OpenCuriaPush");

/**
 * Takes a signed-out account off the screen: its notifications, its Live
 * Activity and the keys that read its pushes. This works without the server,
 * which may go on sending until it is told or notices.
 */
export async function forgetAccounts(): Promise<void> {
  await native?.forgetAccounts?.();
}
