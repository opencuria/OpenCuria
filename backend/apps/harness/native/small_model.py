"""Small-model runner composition shared by metadata and commit suggestions."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from asgiref.sync import sync_to_async

from apps.harness.agent_settings.service import ProviderConfigService
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import ChatOptions, ProviderAdapter
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from apps.harness.tools import default_tool_registry
from common.exceptions import NotFoundError


async def build_small_model_runner(
    organization_id: uuid.UUID,
    *,
    user_id: int | None = None,
    account_ids: dict[str, str] | None = None,
    on_account_used: Callable[[str], None] | None = None,
    provider_factory: Callable[[uuid.UUID], ProviderAdapter] | None = None,
) -> tuple[HarnessRunner, str] | None:
    """Build a runner on the org's small model, or return None when unset.

    Resolve credentials off the event loop. Callers own account snapshots and
    may register provider use through ``on_account_used`` before each request.
    Without a provider factory the accounts of *user_id* are used; a turn
    without a known user has none.
    """
    config_service = ProviderConfigService()
    config = None
    try:
        config = await sync_to_async(config_service.get_config)(organization_id)
    except NotFoundError:
        config = None
    small_model = ((config.small_model if config else "") or "").strip()
    if not small_model:
        return None
    small_effort = normalize_reasoning_effort(
        (config.small_effort if config else "") or ""
    )
    if provider_factory is not None:
        model_resolver = StaticModelResolver(provider_factory(organization_id)).resolve
    elif user_id is None:
        return None  # provider accounts are only resolved for their owner
    else:
        resolver = await sync_to_async(config_service.build_resolver)(
            organization_id,
            user_id=user_id,
            account_ids=account_ids,
            on_account_used=on_account_used,
        )
        await sync_to_async(resolver.prepare_adapters)()
        model_resolver = resolver.resolve
    chat_options = ChatOptions(reasoning_effort=small_effort) if small_effort else None
    runner = HarnessRunner(
        models=ModelBinding(model_resolver, chat_options),
        tools=default_tool_registry(),
    )
    return runner, small_model
