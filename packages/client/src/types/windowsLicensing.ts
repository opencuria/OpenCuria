/** Windows licensing of an organization and its workspaces. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

/** Windows licensing of an organization (admins only). */
export type WindowsLicensing = Schemas["WindowsLicensingOut"];

/**
 * How an organization licenses its Windows workspaces: product key seats per
 * workspace, licensed members activating through KMS, or no license at all.
 */
export type WindowsLicenseMode = WindowsLicensing["mode"];

/** A product key of the pool. The key itself is write-only. */
export type WindowsProductKey = Schemas["WindowsProductKeyOut"];

/** Windows workspaces of the organization by license kind (counts only). */
export type WindowsLicenseUsage = Schemas["WindowsLicenseUsageOut"];

/** Partial update; `max_running: null` removes the cap. */
export type WindowsLicensingInput = Schemas["WindowsLicensingUpdateIn"];

export type WindowsProductKeyCreateInput = Schemas["WindowsProductKeyCreateIn"];

export type WindowsProductKeyUpdateInput = Schemas["WindowsProductKeyUpdateIn"];
