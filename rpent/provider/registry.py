# Copyright (c) 2026 uni-robot-agent contributors (MIT License).
# Adapted for RPent unified Codex provider gateway.

"""Provider profiles and supported Codex (Responses) -> upstream protocol pairs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from rpent.provider.backends.aliyun.chat_completions import AliyunChatCompletionsAdapter
from rpent.provider.backends.deepseek.chat_completions import (
    DeepSeekChatCompletionsAdapter,
)
from rpent.provider.backends.minimax.chat_completions import (
    MiniMaxChatCompletionsAdapter,
)
from rpent.provider.backends.moonshot.chat_completions import (
    MoonshotChatCompletionsAdapter,
)
from rpent.provider.backends.omnirouter.chat_completions import (
    OmniChatCompletionsAdapter,
)
from rpent.provider.backends.omnirouter.messages import OmniMessagesAdapter
from rpent.provider.backends.passthrough import PassthroughAdapter
from rpent.provider.backends.tencent.responses import TencentResponsesAdapter
from rpent.provider.backends.volcengine.responses import VolcengineResponsesAdapter
from rpent.provider.contracts import ProviderAdapter


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    client_protocol: str
    upstream_protocol: str
    factory: Callable[[], ProviderAdapter]


_PROFILES: dict[str, ProviderProfile] = {
    profile.name: profile
    for profile in (
        ProviderProfile(
            "passthrough.responses",
            "responses",
            "responses",
            partial(PassthroughAdapter, "responses"),
        ),
        ProviderProfile(
            "aliyun.chat_completions",
            "responses",
            "chat_completions",
            AliyunChatCompletionsAdapter,
        ),
        ProviderProfile(
            "deepseek.chat_completions",
            "responses",
            "chat_completions",
            DeepSeekChatCompletionsAdapter,
        ),
        ProviderProfile(
            "omnirouter.chat_completions",
            "responses",
            "chat_completions",
            OmniChatCompletionsAdapter,
        ),
        ProviderProfile(
            "omnirouter.messages",
            "responses",
            "messages",
            OmniMessagesAdapter,
        ),
        ProviderProfile(
            "moonshot.chat_completions",
            "responses",
            "chat_completions",
            MoonshotChatCompletionsAdapter,
        ),
        ProviderProfile(
            "minimax.chat_completions",
            "responses",
            "chat_completions",
            MiniMaxChatCompletionsAdapter,
        ),
        ProviderProfile(
            "volcengine.responses",
            "responses",
            "responses",
            VolcengineResponsesAdapter,
        ),
        ProviderProfile(
            "tencent.responses",
            "responses",
            "responses",
            TencentResponsesAdapter,
        ),
    )
}


def list_provider_profiles(*, client_protocol: str | None = None) -> tuple[str, ...]:
    return tuple(
        name
        for name, profile in _PROFILES.items()
        if client_protocol is None or profile.client_protocol == client_protocol
    )


def validate_provider_profile(
    name: str, *, client_protocol: str = "responses"
) -> ProviderProfile:
    try:
        profile = _PROFILES[name]
    except KeyError:
        raise ValueError(
            f"Unknown provider profile {name!r}; choose from {', '.join(list_provider_profiles())}"
        ) from None
    if profile.client_protocol != client_protocol:
        raise ValueError(
            f"Provider profile {name!r} requires {profile.client_protocol} input, "
            f"not {client_protocol}; choose from {', '.join(list_provider_profiles(client_protocol=client_protocol))}"
        )
    return profile


def build_provider_adapter(
    name: str, *, client_protocol: str = "responses"
) -> ProviderAdapter:
    return validate_provider_profile(name, client_protocol=client_protocol).factory()
