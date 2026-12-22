"""Default Bhashini TTS client factory."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence

from ..cache import AsyncCache, CacheKeyBuilder
from ..config import Settings
from ..languages import LanguageRegistry
from ..providers import CapabilityId, ProviderRegistry
from ..providers.factories import (
    ProviderFactoryRegistry,
    configured_provider_factories,
    default_provider_factories,
)
from ..routing import OrderedRouter, RouteSelector, resolve_route_names
from .cache import TTSCacheEntry, create_tts_cache
from .client import TTSClient
from .protocols import TTSProvider

logger = logging.getLogger(__name__)


def get_tts_client(
    settings: Settings | None = None,
    *,
    providers: Sequence[TTSProvider] | None = None,
    additional_providers: Sequence[TTSProvider] = (),
    provider_factories: ProviderFactoryRegistry | None = None,
    env: Mapping[str, str] | None = None,
    language_registry: LanguageRegistry | None = None,
    route_selector: RouteSelector | None = None,
    cache: AsyncCache[TTSCacheEntry] | None = None,
    cache_keys: CacheKeyBuilder | None = None,
) -> TTSClient:
    use_configured_routes = providers is None or settings is not None
    settings = settings or Settings.load(env=env)
    language_registry = language_registry or settings.language_registry()
    registry = ProviderRegistry()
    if providers is not None:
        for provider in providers:
            registry.register(provider)
    else:
        values = os.environ if env is None else env
        for built_provider in configured_provider_factories(
            CapabilityId.TEXT_TO_SPEECH, settings, provider_factories
        ).build(CapabilityId.TEXT_TO_SPEECH, settings, values):
            registry.register(built_provider)

    for provider in additional_providers:
        registry.register(provider)

    default_route = tuple(provider.identity.provider for provider in registry.all())
    registered_names = set(default_route)
    configured_route = (
        settings.routes.get(CapabilityId.TEXT_TO_SPEECH.value, default_route)
        if use_configured_routes
        else default_route
    )
    normalized_route = tuple(
        "edge_tts" if name == "edge" and "edge_tts" in registered_names else name
        for name in configured_route
    )
    if use_configured_routes and CapabilityId.TEXT_TO_SPEECH.value in settings.routes:
        known = set(registered_names)
        if providers is None:
            factories = provider_factories or default_provider_factories()
            known.update(
                item.provider_id for item in factories.for_capability(CapabilityId.TEXT_TO_SPEECH)
            )
        route = resolve_route_names(
            CapabilityId.TEXT_TO_SPEECH, normalized_route, registered_names, known
        )
    else:
        route = default_route

    router = OrderedRouter(registry, {CapabilityId.TEXT_TO_SPEECH: route}, selector=route_selector)
    selected_cache = cache if cache is not None else create_tts_cache(settings.cache)
    return TTSClient(
        router,
        cache=selected_cache,
        cache_keys=cache_keys or CacheKeyBuilder(settings.cache.namespace),
        language_registry=language_registry,
    )
