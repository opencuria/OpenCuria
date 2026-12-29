import React from "react";
import { renderFrom } from "../../routes";
import { DevicesPage } from "./DevicesPage";
import { PasswordPage } from "./PasswordPage";
import { ProfilePage } from "./ProfilePage";

const ACCOUNT_PAGES = {
  profile: () => <ProfilePage />,
  password: () => <PasswordPage />,
  devices: () => <DevicesPage />,
};

/**
 * Pages of the signed-in user's own account: name, password and signed-in
 * devices. Returns `undefined` for routes this group does not own.
 */
export function renderAccountRoute(
  page: string,
  argument: string,
): React.ReactNode {
  return renderFrom(ACCOUNT_PAGES, page, argument);
}
