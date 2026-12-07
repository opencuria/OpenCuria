import { providerAccountInfo } from "@opencuria/chat-core/providerAccounts";
import { routed } from "../../routeElement.fixtures";
import { AgentsPage } from "./AgentsPage";
import { renderModelsRoute } from "./index";
import { ProviderAccountPage } from "./ProviderAccountPage";
import { ProviderAccountsPage } from "./ProviderAccountsPage";
import { ProvidersPage } from "./ProvidersPage";

const chatgpt = providerAccountInfo("chatgpt");

describe("renderModelsRoute", () => {
  it("routes the provider and agent lists", () => {
    expect(routed(renderModelsRoute("providers", ""))?.type).toBe(
      ProvidersPage,
    );
    expect(routed(renderModelsRoute("agents", ""))?.type).toBe(AgentsPage);
  });

  it("routes a provider's accounts by a known provider id only", () => {
    expect(routed(renderModelsRoute("provider", "chatgpt"))).toEqual({
      type: ProviderAccountsPage,
      props: { provider: chatgpt },
    });
    expect(routed(renderModelsRoute("provider", "unknown"))).toBeNull();
  });

  it("routes an account, or a new one, of a known provider", () => {
    expect(
      routed(renderModelsRoute("provider-account", "chatgpt:a:b")),
    ).toEqual({
      type: ProviderAccountPage,
      props: { provider: chatgpt, accountId: "a:b" },
    });
    expect(
      routed(renderModelsRoute("provider-account", "chatgpt:new"))?.props,
    ).toEqual({ provider: chatgpt, accountId: null });
    expect(routed(renderModelsRoute("provider-account", "chatgpt"))).toBeNull();
    expect(routed(renderModelsRoute("provider-account", "nope:a"))).toBeNull();
  });

  it("leaves other routes to other groups", () => {
    expect(routed(renderModelsRoute("runners", ""))).toBeNull();
  });
});
