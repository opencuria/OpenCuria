import { routed } from "../../routeElement.fixtures";
import { DevicesPage } from "./DevicesPage";
import { renderAccountRoute } from "./index";
import { PasswordPage } from "./PasswordPage";
import { ProfilePage } from "./ProfilePage";

describe("renderAccountRoute", () => {
  it.each([
    ["profile", ProfilePage],
    ["password", PasswordPage],
    ["devices", DevicesPage],
  ])("routes %s", (page, type) => {
    expect(routed(renderAccountRoute(page, ""))).toEqual({ type, props: {} });
  });

  it("owns only the account pages", () => {
    expect(routed(renderAccountRoute("runners", ""))).toBeNull();
  });
});
