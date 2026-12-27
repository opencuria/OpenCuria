/** The installation: its version and the hint at a newer one. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

/** The installed version, a newer one and how to install it. */
export type InstanceUpdate = Schemas["InstanceUpdateOut"];

export type InstanceUpdateInput = Schemas["InstanceUpdateIn"];
