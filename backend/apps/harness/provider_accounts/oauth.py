"""ChatGPT device OAuth lifecycle for provider accounts."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.harness.models.provider_accounts import ProviderOAuthFlow
from apps.harness.providers import chatgpt_oauth
from apps.harness.providers.base import ProviderError
from apps.harness.repositories.provider_oauth import ProviderOAuthRepository
from apps.organizations.services import OrganizationService
from common.exceptions import AuthenticationError, NotFoundError

from .catalog import clear_models_cache
from .service import ProviderAccountService

CHATGPT_OAUTH_FLOW_EXPIRES_SECONDS = 600
#: Claim outcomes other than "claimed", as reported to the poller.
_CLAIM_STATUSES = {"polling": "pending"}
#: Provider poll outcomes that end a flow.
_TERMINAL_POLL_STATUSES = {
    "expired": ProviderOAuthFlow.Status.EXPIRED,
    "denied": ProviderOAuthFlow.Status.DENIED,
}


@dataclass(frozen=True)
class _ClaimedPoll:
    """A flow this poller claimed, fenced by its poll token."""

    flow_id: uuid.UUID
    organization_id: uuid.UUID
    user: User
    poll_token: uuid.UUID


def _settled_status(flow: ProviderOAuthFlow) -> dict[str, str] | None:
    """Return the status of a flow that needs no provider poll."""
    if flow.status == ProviderOAuthFlow.Status.CONSUMED:
        return {"status": "connected", "account_id": flow.connected_account_id}
    if flow.status == ProviderOAuthFlow.Status.CANCELLED:
        return {"status": "cancelled"}
    if flow.status in (
        ProviderOAuthFlow.Status.EXPIRED,
        ProviderOAuthFlow.Status.DENIED,
    ):
        return {"status": flow.status}
    return None


class ProviderOAuthService:
    """Manage user-bound, durable ChatGPT device authorization flows."""

    def __init__(self, accounts: ProviderAccountService | None = None) -> None:
        self.accounts = accounts or ProviderAccountService()
        self.organizations = OrganizationService()

    async def start(
        self,
        *,
        organization_id: uuid.UUID,
        user: User,
        label: str = "",
        shared: bool | None = None,
        account_id: uuid.UUID | str | None = None,
    ) -> dict[str, Any]:
        """Start an isolated flow after validating the exact target account."""
        user_id = user.id
        membership = await sync_to_async(self.organizations.require_active_membership)(
            user_id, organization_id
        )
        target = None
        if account_id is not None:
            target = await sync_to_async(self.accounts.get_account)(
                organization_id, user_id, account_id, manage=True
            )
            if target.provider != "chatgpt":
                raise NotFoundError("ProviderAccount", str(account_id))
        requested_shared = (
            target.user_id is None
            if shared is None and target is not None
            else bool(shared)
        )
        if requested_shared and membership.role != "admin":
            raise AuthenticationError("Only org admins can share provider accounts")
        if target is not None and requested_shared != (target.user_id is None):
            raise ValueError("shared must match the target account's scope")
        resolved_label = (label or (target.label if target else "ChatGPT")).strip()
        if not resolved_label:
            raise ValueError("label must not be empty")
        if len(resolved_label) > 255:
            raise ValueError("label must be at most 255 characters")

        flow_result = await chatgpt_oauth.start_device_flow()
        membership = await sync_to_async(self.organizations.require_active_membership)(
            user_id, organization_id
        )
        if requested_shared and membership.role != "admin":
            raise AuthenticationError("Only org admins can share provider accounts")
        if target is not None:
            target = await sync_to_async(self.accounts.get_account)(
                organization_id, user_id, target.id, manage=True
            )
        await sync_to_async(ProviderOAuthRepository.cleanup_expired)()
        flow = await sync_to_async(ProviderOAuthRepository.create)(
            organization_id=organization_id,
            user_id=user_id,
            target_account_id=target.id if target is not None else None,
            label=resolved_label,
            shared=requested_shared,
            device_auth_id=flow_result.device_auth_id,
            user_code=flow_result.user_code,
            interval=flow_result.interval,
        )
        return {
            "flow_id": str(flow.id),
            "user_code": flow_result.user_code,
            "verification_url": flow_result.verification_url,
            "interval": flow_result.interval,
            "expires_in": CHATGPT_OAUTH_FLOW_EXPIRES_SECONDS,
        }

    async def status(
        self,
        *,
        organization_id: uuid.UUID,
        user: User,
        flow_id: uuid.UUID | str,
    ) -> dict[str, str]:
        """Poll one flow once, never disclosing OAuth tokens to the caller."""
        user_id = user.id
        await sync_to_async(self.organizations.require_active_membership)(
            user_id, organization_id
        )
        flow = await sync_to_async(ProviderOAuthRepository.get_owned)(
            flow_id, organization_id, user_id
        )
        if flow is None:
            return {"status": "no_flow"}
        settled = _settled_status(flow)
        if settled is not None:
            return settled
        await self._revalidate_access(flow, organization_id, user_id)
        claimed, state = await sync_to_async(ProviderOAuthRepository.claim)(
            flow.id, organization_id, user_id
        )
        if state != "claimed" or claimed is None:
            return {"status": _CLAIM_STATUSES.get(state, state)}
        if claimed.poll_token is None:
            raise ValueError("A claimed OAuth flow has no poll token")
        poll = _ClaimedPoll(
            flow_id=flow.id,
            organization_id=organization_id,
            user=user,
            poll_token=claimed.poll_token,
        )
        device_auth_id, user_code = await sync_to_async(
            ProviderOAuthRepository.device_codes
        )(claimed)
        try:
            result = await chatgpt_oauth.poll_device_flow_once(
                device_auth_id, user_code
            )
            return await self._apply_poll_result(poll, result)
        except BaseException as exc:
            await sync_to_async(ProviderOAuthRepository.release_to_pending)(
                poll.flow_id, poll.poll_token
            )
            if isinstance(exc, chatgpt_oauth.OAuthError) and not isinstance(
                exc, ProviderError
            ):
                raise ProviderError(str(exc)) from exc
            raise

    async def _revalidate_access(
        self, flow: ProviderOAuthFlow, organization_id: uuid.UUID, user_id: int
    ) -> None:
        """Revalidate target access and the sharing role before every poll."""
        membership = await sync_to_async(self.organizations.require_active_membership)(
            user_id, organization_id
        )
        if flow.target_account_id is not None:
            target = await sync_to_async(self.accounts.get_account)(
                organization_id, user_id, flow.target_account_id, manage=True
            )
            if target.provider != "chatgpt":
                raise NotFoundError("ProviderAccount", str(flow.target_account_id))
        if flow.shared and membership.role != "admin":
            raise AuthenticationError("Only org admins can share provider accounts")

    async def _apply_poll_result(
        self, poll: _ClaimedPoll, result: chatgpt_oauth.DeviceFlowPollResult
    ) -> dict[str, str]:
        """Settle a claimed flow from one provider poll."""
        if result.status == "pending":
            await sync_to_async(ProviderOAuthRepository.release_to_pending)(
                poll.flow_id, poll.poll_token
            )
            return {"status": "pending"}
        terminal = _TERMINAL_POLL_STATUSES.get(result.status)
        if terminal is not None:
            await sync_to_async(ProviderOAuthRepository.set_terminal)(
                poll.flow_id, terminal, poll.poll_token
            )
            return {"status": result.status}
        tokens = result.tokens
        if tokens is None:
            await sync_to_async(ProviderOAuthRepository.release_to_pending)(
                poll.flow_id, poll.poll_token
            )
            raise ProviderError("OAuth completed without tokens")
        credentials: dict[str, Any] = {
            "access": tokens.access,
            "refresh": tokens.refresh,
            "expires": tokens.expires,
            "account_id": tokens.account_id or "",
            "residency": tokens.residency or "",
        }
        try:
            completed = await sync_to_async(self._complete)(
                poll.flow_id,
                poll.organization_id,
                poll.user,
                credentials,
                poll.poll_token,
            )
        except (AuthenticationError, NotFoundError):
            await sync_to_async(ProviderOAuthRepository.set_terminal)(
                poll.flow_id, ProviderOAuthFlow.Status.CANCELLED, poll.poll_token
            )
            return {"status": "cancelled"}
        if not completed:
            return {"status": "cancelled"}
        return {"status": "connected", "account_id": tokens.account_id or ""}

    def _complete(
        self,
        flow_id: uuid.UUID,
        organization_id: uuid.UUID,
        user: User,
        credentials: dict[str, Any],
        poll_token: uuid.UUID,
    ) -> bool:
        """Save exact account and consume its flow as one transaction."""
        with self.accounts.repository.account_transaction():
            flow = ProviderOAuthRepository.claim_completion(
                flow_id, organization_id, user.id, poll_token
            )
            if flow is None:
                return False
            membership = self.organizations.require_active_membership(
                user.id, organization_id
            )
            if flow.shared and membership.role != "admin":
                raise AuthenticationError("Only org admins can share provider accounts")
            if flow.target_account_id is not None:
                target = self.accounts.get_account(
                    organization_id,
                    user.id,
                    flow.target_account_id,
                    manage=True,
                )
                if (
                    target.provider != "chatgpt"
                    or (target.user_id is None) != flow.shared
                ):
                    raise NotFoundError("ProviderAccount", str(flow.target_account_id))
            account = self.accounts.save_account(
                organization_id=organization_id,
                user=user,
                provider="chatgpt",
                payload={"label": flow.label, "shared": flow.shared, **credentials},
                account_id=flow.target_account_id,
            )
            self.accounts.selected_accounts(organization_id, user.id)
            ProviderOAuthRepository.mark_completed(
                flow,
                str(account.id),
                str(credentials.get("account_id") or ""),
            )
            clear_models_cache(str(organization_id))
            return True

    def cancel(
        self,
        *,
        organization_id: uuid.UUID,
        user: User,
        flow_id: uuid.UUID | str,
    ) -> bool:
        """Cancel the specified flow within the caller's organization and user."""
        user_id = user.id
        self.organizations.require_active_membership(user_id, organization_id)
        return ProviderOAuthRepository.cancel(flow_id, organization_id, user_id)
