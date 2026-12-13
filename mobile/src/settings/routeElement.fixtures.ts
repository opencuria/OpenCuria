/** Reads the page element a settings route renders, for the route table tests. */
import { isValidElement, type ReactNode } from "react";

/** The component and props of a routed page; null when the route renders none. */
export function routed(
  node: ReactNode,
): { type: unknown; props: Record<string, unknown> } | null {
  if (node === undefined) return null;
  if (!isValidElement<Record<string, unknown>>(node))
    throw new Error("The route rendered no element.");
  return { type: node.type, props: node.props };
}
