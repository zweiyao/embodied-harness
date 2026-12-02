# Copyright (c) 2026 uni-robot-agent contributors (MIT License).
# Adapted for RPent unified Codex provider gateway.

"""Unified multi-model protocol translation gateway for the Codex SDK planner."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from rpent.provider.client import ModelClient
from rpent.provider.contracts import DecodedResponse, EncodedRequest, ProviderAdapter
from rpent.provider.gateway import ProviderGateway
from rpent.provider.recording.exchanges import get_model_exchange_error
from rpent.provider.registry import (
    ProviderProfile,
    build_provider_adapter,
    list_provider_profiles,
    validate_provider_profile,
)


@contextmanager
def open_provider_gateway(
    upstream_base_url: str | None,
    *,
    provider_profile: str | None,
    trace_dir: Path | str | None = None,
    request_timeout_s: float = 600,
    max_retries: int = 1,
) -> Iterator[tuple[str | None, ProviderGateway | None]]:
    """Open an in-process loopback Responses gateway when a provider_profile is set.

    When ``provider_profile`` is ``None``, yields ``(upstream_base_url, None)``
    with zero overhead so native OpenAI Codex runs keep identical wire settings.
    """
    if not provider_profile:
        yield upstream_base_url, None
        return
    validate_provider_profile(provider_profile, client_protocol="responses")
    if not upstream_base_url or not upstream_base_url.strip():
        raise ValueError(
            f"provider_profile={provider_profile!r} requires --base-url or CODEX_BASE_URL"
        )
    gateway = ProviderGateway(
        upstream_base_url,
        provider_profile=provider_profile,
        trace_dir=trace_dir,
        request_timeout_s=request_timeout_s,
        max_retries=max_retries,
    )
    url = gateway.start()
    try:
        yield url, gateway
    finally:
        records = gateway.trace_records
        gateway.persist_report(
            {
                "provider_profile": provider_profile,
                "upstream_base_url": upstream_base_url,
                "exchange_count": len(records),
                "exchange_error": get_model_exchange_error(records, interrupted=True),
            }
        )
        gateway.stop()


__all__ = [
    "DecodedResponse",
    "EncodedRequest",
    "ModelClient",
    "ProviderAdapter",
    "ProviderGateway",
    "ProviderProfile",
    "build_provider_adapter",
    "get_model_exchange_error",
    "list_provider_profiles",
    "open_provider_gateway",
    "validate_provider_profile",
]
