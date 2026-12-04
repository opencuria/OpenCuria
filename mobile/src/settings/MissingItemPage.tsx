import React from "react";
import { loadFailure } from "./sections";
import { SettingsPage } from "./SettingsPage";

interface MissingItemPageProps {
  /** The page title, e.g. "Runner". */
  title: string;
  /** What failed to load, e.g. "runner" in "Couldn’t load runner". */
  things: string;
  /** The list the item comes from. */
  resource: {
    data: unknown;
    error: string | null;
    reload: () => Promise<unknown>;
  };
  /** The item no longer exists, e.g. "Runner unavailable". */
  unavailable: { title: string; description: string };
  testID?: string;
}

/**
 * The page of an item that is not there: loading, failed to load with
 * Retry, or no longer existing.
 */
export function MissingItemPage({
  title,
  things,
  resource,
  unavailable,
  testID,
}: MissingItemPageProps): React.JSX.Element {
  return (
    <SettingsPage
      title={title}
      sections={[]}
      loading={!resource.data && !resource.error}
      empty={
        loadFailure(things, resource) ?? {
          ...unavailable,
          symbol: "exclamationmark.triangle",
        }
      }
      testID={testID}
    />
  );
}
