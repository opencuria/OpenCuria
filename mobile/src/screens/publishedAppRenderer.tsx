/** Published apps in a transcript, as cards with their one action. */
import { useCallback } from "react";
import { PublishedAppCard } from "../apps/PublishedAppCard";
import type { AppsState } from "../apps/useApps";
import type { RenderPublishedApp } from "../components/messages/ChatMessages.types";

/** Renders a published app reference as a card, stable while `apps` is. */
export function usePublishedAppRenderer(apps: AppsState): RenderPublishedApp {
  return useCallback(
    (reference) => <PublishedAppCard reference={reference} apps={apps} />,
    [apps],
  );
}
