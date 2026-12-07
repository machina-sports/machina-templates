"""Machina AI intelligent router v1.

This connector intentionally ships as one installable Python file.  The connector
runtime currently persists only the declared ``filename`` from the connector
manifest, so architectural boundaries are represented by the small classes in
this module instead of nested packages.

The module has no provider SDK imports at import time.  Provider libraries are
loaded only after policy selects a route.  The server runtime injects the
``machina_router_runtime`` (RouterRuntimeServices) and ``machina_delegate``
globals; a legacy ``runtime`` global and the ``_runtime`` param remain as
offline/test fallbacks.
"""

import base64
import copy
import importlib
import ipaddress
import json
import mimetypes
import os
import re
import socket
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

CONTRACT_VERSION = "v1"
FIXED_PROVIDER_ENDPOINTS = {
    "cerebras": "https://api.cerebras.ai/v1",
    "vercel_gateway": "https://ai-gateway.vercel.sh/v1",
}
# Request fields that would let a caller reshape the gateway's provider options
# (retention, BYOK, routing). Those belong to runtime policy, never to a workflow.
GATEWAY_POLICY_FIELDS = {
    "provider_options",
    "providerOptions",
    "extra_body",
    "zero_data_retention",
    "zeroDataRetention",
    "byok",
}
GATEWAY_ZDR_BODY = {"providerOptions": {"gateway": {"zeroDataRetention": True}}}
# Gateway model families whose answers are themselves grounded web search with
# sources. Listing any other gateway model under `search_answer` would hand back
# an ungrounded chat answer labelled as search, so the route refuses it.
GATEWAY_SEARCH_MODEL_PREFIXES = ("perplexity/",)
# Gateway search goes over the AI SDK protocol, the only gateway surface that
# returns Perplexity's sources (the OpenAI-compatible endpoints drop them). These
# are the request headers @ai-sdk/gateway sends for a non-streaming generate.
GATEWAY_LANGUAGE_MODEL_PATH = "/v3/ai/language-model"
GATEWAY_LANGUAGE_MODEL_HEADERS = {
    "ai-gateway-protocol-version": "0.0.1",
    "ai-gateway-auth-method": "api-key",
    "ai-language-model-specification-version": "3",
    "ai-language-model-streaming": "false",
}
# Caller options the gateway search route does not implement. They are refused
# by name instead of being dropped, so a workflow never believes a filter (or a
# tool, or a schema) was applied when it was not.
GATEWAY_SEARCH_UNSUPPORTED_OPTIONS = (
    "tools",
    "response_format",
    "seed",
    "search_recency_filter",
    "search_domain_filter",
    "search_after_date_filter",
    "search_before_date_filter",
    "last_updated_after_filter",
    "last_updated_before_filter",
    "search_mode",
    "web_search_options",
    "return_related_questions",
    "return_images",
    "reasoning_effort",
    "disable_search",
    "enable_search_classifier",
)
TRANSIENT_ERRORS = {
    "provider_timeout",
    "provider_rate_limited",
    "provider_unavailable",
    "provider_bad_response",
}
SECURITY_FIELDS = {
    "api_key",
    "credential",
    "endpoint",
    "base_url",
    "deployment",
    "api_version",
    "callback_url",
}
PROVIDER_ALIASES = {
    "vertex": "vertex_ai",
    "google_vertex": "vertex_ai",
    "gemini": "vertex_ai",
    "ai_studio": "google_ai_studio",
    "google_ai": "google_ai_studio",
    "azure": "azure_foundry",
    "azure_openai": "azure_foundry",
    "grok": "xai",
    "nim": "nvidia_nim",
    "nvidia": "nvidia_nim",
    "byteplus": "byteplus_modelark",
    "modelark": "byteplus_modelark",
    "google_speech_to_text": "google_speech",
    "vertex_model_garden": "vertex_anthropic",
    "model_garden": "vertex_anthropic",
    "anthropic_vertex": "vertex_anthropic",
    "anthropic": "vertex_anthropic",
    "claude": "vertex_anthropic",
    "cerebras_cloud": "cerebras",
    "vercel": "vercel_gateway",
    "vercel_ai_gateway": "vercel_gateway",
}
COMMANDS = {
    "invoke_prompt": ("chat", "factory"),
    "invoke_chat": ("chat", "execute"),
    "completion_receipt": ("chat", "execute"),
    "invoke_embedding": ("embedding", "factory"),
    "embed_query": ("embedding", "execute"),
    "embed_documents": ("embedding", "execute"),
    "invoke_search": ("search_answer", "execute"),
    "invoke_image": ("image", "execute"),
    "generate_image": ("image", "execute"),
    "edit_image": ("image", "execute"),
    "invoke_video": ("video", "execute"),
    "transcribe_audio_to_text": ("transcription", "execute"),
    "invoke_transcribe": ("transcription", "execute"),
    "invoke_tts": ("tts", "execute"),
    "get_text_to_speech": ("tts", "execute"),
    "list_voices": ("voice", "execute"),
    "get_voices": ("voice", "execute"),
    "invoke_clone_instant_voice": ("voice", "execute"),
    "invoke_train_pro_voice": ("voice", "execute"),
    "invoke_synthesize_custom_voice": ("voice", "execute"),
    "invoke_music": ("music", "execute"),
    "list_models": ("management", "execute"),
    "health": ("management", "execute"),
}
CAPABILITY_ALIASES = {
    "search-answer": "search_answer",
    "search": "search_answer",
    "embeddings": "embedding",
    "speech_to_text": "transcription",
    "text_to_speech": "tts",
}
FIELD_ALIASES = {
    "model": ("model_name", "engine"),
    "api_key": ("credential",),
    "organization": ("org_id",),
    "project": ("project_id",),
    "endpoint": ("azure_endpoint",),
    "base_url": (),
    "deployment": ("azure_deployment", "deployment_name"),
    "api_version": ("azure_api_version",),
    "audio_path": ("audio-path",),
    "image_paths": ("image_path", "images"),
    "timeout_ms": ("timeout",),
    "task_id": ("id",),
}
HEADER_FIELDS = {
    "api_key",
    "credential",
    "organization",
    "org_id",
    "project",
    "project_id",
    "api_version",
}
PATH_FIELDS = {"task_id", "id", "operation"}
# An operator binds providers.vertex_ai to vault references; no caller source may
# name any of these fields on a bound route.
VAULT_BINDING_FIELDS = ("credential_vault_ref", "project_vault_ref", "vault_scope_allowlist")
VAULT_CALLER_FIELDS = {"credential", "api_key", "project", "project_id", "location", *VAULT_BINDING_FIELDS}
SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


# A credential is sometimes stored as a whole Authorization header value
# ("Bearer xai-...") because that is what a restapi connector's securityScheme
# asks for, and sometimes as the bare token because that is what an SDK client
# wants. The same secret then cannot serve both paths: every client here does
# `Bearer {api_key}`, so a stored scheme produces "Bearer Bearer ..." and the
# provider rejects it with a message that says nothing about the real cause.
# Accept either form and hand the adapters the bare token.
_AUTH_SCHEME = re.compile(r"^\s*(?:bearer|token)\s+", re.IGNORECASE)
_CREDENTIAL_FIELDS = {"credential", "api_key"}


def _bare_credential(field_name: str, value: Any) -> Any:
    if field_name not in _CREDENTIAL_FIELDS or not isinstance(value, str):
        return value
    return _AUTH_SCHEME.sub("", value).strip() or value


DEFAULT_CONFIG: Dict[str, Any] = {
    "version": 1,
    "policy": {
        "default_profile": "balanced",
        "allow_workflow_credentials": False,
        "allow_custom_base_url": False,
        "allow_remote_media": False,
        "allowed_endpoint_hosts": [],
        "allowed_remote_media_hosts": [],
        "allowed_callback_urls": [],
        "default_timeout_ms": 30000,
        "max_timeout_ms": 120000,
        "total_deadline_ms": 120000,
        "max_retries": 0,
        "log_raw_prompts": False,
        "log_raw_responses": False,
    },
    "media": {
        "allowed_roots": [],
        "max_input_bytes": 25 * 1024 * 1024,
        "allowed_schemes": ["https"],
    },
    "defaults": {
        "chat": {"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"},
        "embedding": {"provider": "vertex_ai", "model": "text-embedding-004"},
        "search_answer": {"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"},
        "transcription": {"provider": "google_speech", "model": "latest_long"},
    },
    # What each profile is for, in the router's own words. A workflow names an
    # intent ("social_pulse") and never a vendor, so swapping the model behind an
    # intent is a router change rather than an edit to every workflow that uses
    # it. Kept beside the routes so the two cannot drift.
    "profile_intents": {
        "default": "General prompting where nothing else applies.",
        "balanced": "Everyday generation: reasonable quality at reasonable cost.",
        "quality": "Highest fidelity, when the answer is worth the latency.",
        "cheap": "High volume, low stakes.",
        "long_context": "Inputs too large for the everyday route.",
        "fast": "Lowest latency, for interactive surfaces.",
        "private_runtime": "Must run inside a private runtime.",
        "open_source": "Open-weight models only.",
        "multimodal": "Inputs beyond text.",
        "social_pulse": "What the public is saying right now, paraphrased in aggregate. Live social retrieval, never verbatim quotes.",
        "live_search": "Facts that change between crawls: news, announcements, breaking events. Returns citations.",
    },
    "profiles": {
        "default": {
            "chat": [{"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"}],
            "embedding": [{"provider": "vertex_ai", "model": "text-embedding-004"}],
        },
        "balanced": {
            "chat": [{"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"}],
            "embedding": [{"provider": "vertex_ai", "model": "text-embedding-004"}],
            "search_answer": [{"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"}],
        },
        "quality": {
            "chat": [{"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"}],
        },
        "cheap": {
            "chat": [{"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"}],
        },
        "long_context": {
            "chat": [{"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"}],
        },
        "fast": {"chat": [
            {"provider": "cerebras", "model": "gpt-oss-120b"},
            {"provider": "groq", "model": "openai/gpt-oss-120b"},
        ]},
        "private_runtime": {"chat": [{"provider": "nvidia_nim"}]},
        "open_source": {"chat": [{"provider": "nvidia_nim"}]},
        "multimodal": {},
        # xAI leads these two because live social and web retrieval is what it is
        # for; Vertex follows so an absent XAI credential costs recency, not the
        # whole run.
        "social_pulse": {
            "search_answer": [
                {"provider": "xai", "model": "grok-4.6"},
                {"provider": "vertex_ai", "model": "gemini-3.7-flash"},
            ],
            "chat": [
                {"provider": "xai", "model": "grok-4.6"},
                {"provider": "vertex_ai", "model": "gemini-3.7-flash"},
            ],
        },
        "live_search": {
            "search_answer": [
                {"provider": "xai", "model": "grok-4.6"},
                {"provider": "vertex_ai", "model": "gemini-3.7-flash"},
            ],
        },
    },
    "remaps": {"families": {}, "capabilities": {}, "profiles": {}},
    "fallbacks": {
        "chat": {
            "cerebras": [{"provider": "groq", "model": "openai/gpt-oss-120b"}],
        },
    },
    "providers": {
        "vertex_ai": {
            "enabled": True,
            "adapter": "google_genai",
            "credential_env": "TEMP_CONTEXT_VARIABLE_VERTEX_AI_CREDENTIAL",
            "project_env": "TEMP_CONTEXT_VARIABLE_VERTEX_AI_PROJECT_ID",
            "location": "global",
            "allowed_models": {
                "chat": ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.5-flash-lite"],
                "embedding": ["text-embedding-004"],
                "search_answer": ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro"],
                "image": ["gemini-3.1-flash-image"],
                "video": [],
                "tts": [],
                "music": [],
                "voice": [],
            },
        },
        "vertex_anthropic": {
            # Anthropic Claude on Vertex AI Model Garden.  Reuses the same Vertex
            # service-account as ``vertex_ai``; Claude is billed under the GCP
            # project, so no separate Anthropic credential is required.  Chat
            # only — no embedding/search/media parity on Vertex.
            #
            # Ships dormant: enable per-environment (Entain first) via router
            # config ``providers.vertex_anthropic.enabled: true`` so the Claude
            # cutover is a controlled canary, not a global default flip.
            "enabled": False,
            "adapter": "vertex_anthropic",
            "credential_env": "TEMP_CONTEXT_VARIABLE_VERTEX_AI_CREDENTIAL",
            "project_env": "TEMP_CONTEXT_VARIABLE_VERTEX_AI_PROJECT_ID",
            "location": "global",
            "allowed_models": {
                # Bare Model Garden ids (current-gen Claude uses no prefix / date
                # suffix on Vertex).  Exact availability is per-project — validate
                # in the target Vertex project and override via router config
                # (providers.vertex_anthropic.allowed_models.chat).
                "chat": [
                    "claude-haiku-4-5",
                    "claude-sonnet-4-6",
                    "claude-sonnet-5",
                    "claude-opus-4-8",
                    # Opt-in only: not referenced by any default, profile, or fallback.
                    "claude-haiku-5-5",
                ],
            },
        },
        "google_ai_studio": {
            "enabled": False,
            "adapter": "google_genai",
            "credential_env": "TEMP_CONTEXT_VARIABLE_GOOGLE_AI_API_KEY",
            "allowed_models": {"chat": [], "embedding": [], "search_answer": [], "image": [], "video": [], "tts": [], "music": [], "voice": []},
        },
        "openai": {
            "enabled": False,
            "adapter": "openai_compatible",
            "credential_env": "TEMP_CONTEXT_VARIABLE_OPENAI_API_KEY",
            "endpoint": "https://api.openai.com/v1",
            "allowed_models": {"chat": [], "embedding": [], "transcription": [], "image": []},
        },
        "openai_compatible": {
            "enabled": False,
            "adapter": "openai_compatible",
            "protected": True,
            "allowed_models": {"chat": [], "embedding": [], "transcription": []},
        },
        "azure_foundry": {
            "enabled": False,
            "adapter": "azure_foundry",
            "credential_env": "TEMP_CONTEXT_VARIABLE_AZURE_OPENAI_API_KEY",
            "endpoint_env": "TEMP_CONTEXT_VARIABLE_AZURE_OPENAI_ENDPOINT",
            "deployment_env": "TEMP_CONTEXT_VARIABLE_AZURE_OPENAI_DEPLOYMENT_NAME",
            "allowed_models": {"chat": [], "embedding": []},
        },
        "groq": {
            # Enabled for machina-ai-fast no-regression: credentials resolve from the
            # runtime environment only; absent credential fails typed credential_missing.
            "enabled": True,
            "adapter": "groq",
            "require_credential": True,
            "credential_env": "TEMP_CONTEXT_VARIABLE_GROQ_API_KEY",
            "credential_env_aliases": ["TEMP_CONTEXT_VARIABLE_SDK_GROQ_API_KEY"],
            "allowed_models": {"chat": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]},
        },
        "cerebras": {
            # Dormant until enabled by environment config. The public endpoint,
            # credential source, and model allowlist are operator-owned.
            "enabled": False,
            "adapter": "cerebras",
            "protected": True,
            "fail_closed": False,
            "reject_request_credentials": True,
            "require_credential": True,
            "credential_env": "TEMP_CONTEXT_VARIABLE_CEREBRAS_API_KEY",
            "credential_env_aliases": ["TEMP_CONTEXT_VARIABLE_SDK_CEREBRAS_API_KEY"],
            "endpoint": "https://api.cerebras.ai/v1",
            "allowed_models": {"chat": ["gpt-oss-120b", "gemma-4-31b"]},
        },
        "xai": {
            # Ships enabled but credential-gated: with no XAI key present the
            # route fails typed credential_missing and the profile falls through
            # to its Vertex entry, so enabling this cannot break a tenant that
            # has not bought xAI.
            "enabled": True,
            "adapter": "xai",
            "require_credential": True,
            "credential_env": "TEMP_CONTEXT_VARIABLE_XAI_API_KEY",
            "credential_env_aliases": ["MACHINA_CONTEXT_VARIABLE_GROK_API_KEY"],
            "endpoint": "https://api.x.ai/v1",
            "allowed_models": {
                # grok-4.6 is the model xAI documents for the Agent Tools API
                # that `invoke_search` calls; the older ids stay allowed so a
                # workflow pinning one keeps working.
                "chat": ["grok-4.6", "grok-4-fast", "grok-4-latest", "grok-4.3"],
                "search_answer": ["grok-4.6", "grok-4-fast", "grok-4-latest", "grok-4.3"],
            },
        },
        "vercel_gateway": {
            # Vercel AI Gateway as an optional backend behind this router, not a
            # replacement for it. Dormant until an operator enables it and lists
            # the gateway model ids (e.g. "anthropic/claude-sonnet-4.5") it may use.
            # `zero_data_retention` is an operator opt-in; when false the request
            # omits the field entirely (team-wide ZDR on the Vercel account still
            # applies and is not visible from here).
            # `search_answer` takes only grounded gateway models (perplexity/*,
            # see GATEWAY_SEARCH_MODEL_PREFIXES); it ships empty like chat.
            "enabled": False,
            "adapter": "vercel_gateway",
            "reject_request_credentials": True,
            "require_credential": True,
            "credential_env": "TEMP_CONTEXT_VARIABLE_AI_GATEWAY_API_KEY",
            "credential_env_aliases": ["AI_GATEWAY_API_KEY"],
            "endpoint": "https://ai-gateway.vercel.sh/v1",
            "zero_data_retention": False,
            "allowed_models": {"chat": [], "search_answer": []},
        },
        "perplexity": {
            # Sonar web search (POST /v1/sonar), dormant until an operator enables
            # it. No default, profile or fallback routes here. require_credential
            # stops the OpenAI SDK from silently using an ambient OPENAI_API_KEY.
            # Chat stays empty: only invoke_search is prepared. See PERPLEXITY.md.
            "enabled": False,
            "adapter": "perplexity",
            "require_credential": True,
            "credential_env": "TEMP_CONTEXT_VARIABLE_PERPLEXITY_API_KEY",
            "endpoint": "https://api.perplexity.ai",
            "allowed_models": {"chat": [], "search_answer": ["sonar", "sonar-pro"]},
        },
        "nvidia_nim": {
            "enabled": False,
            "adapter": "nvidia_nim",
            "protected": True,
            "fail_closed": True,
            "endpoint_env": "NVIDIA_NIM_CHAT_BASE_URL",
            "credential_env": "NVIDIA_NIM_CHAT_API_KEY",
            "model_env": "NVIDIA_NIM_CHAT_MODEL",
            "allowed_models_env": "NVIDIA_NIM_CHAT_ALLOWED_MODELS",
            "allowed_models": {"chat": []},
        },
        "byteplus_modelark": {
            "enabled": False,
            "adapter": "byteplus_modelark",
            "credential_env": "TEMP_CONTEXT_VARIABLE_BYTEPLUS_MODELARK_API_KEY",
            "allowed_models": {"video": []},
        },
        "stability": {
            "enabled": False,
            "adapter": "stability",
            "credential_env": "TEMP_CONTEXT_VARIABLE_STABILITY_API_KEY",
            "endpoint": "https://api.stability.ai",
            "allowed_models": {"image": []},
        },
        "elevenlabs": {
            "enabled": False,
            "adapter": "elevenlabs",
            "credential_env": "TEMP_CONTEXT_VARIABLE_ELEVENLABS_API_KEY",
            "endpoint": "https://api.elevenlabs.io/v1",
            "allowed_models": {"tts": [], "voice": []},
        },
        "google_speech": {
            "enabled": True,
            "adapter": "google_speech",
            "credential_env": "TEMP_CONTEXT_VARIABLE_VERTEX_AI_CREDENTIAL",
            "project_env": "TEMP_CONTEXT_VARIABLE_VERTEX_AI_PROJECT_ID",
            "allowed_models": {"transcription": ["latest_long", "latest_short"]},
        },
    },
}


class RouterError(Exception):
    def __init__(self, error_class: str, message: str, *, transient: bool = False, details: Optional[Mapping[str, Any]] = None):
        super().__init__(message)
        self.error_class = error_class
        self.safe_message = message
        self.transient = transient or error_class in TRANSIENT_ERRORS
        self.details = dict(details or {})


@dataclass
class NormalizedRequest:
    command: str
    capability: str
    operation_mode: str
    profile: str
    provider: Optional[str]
    model: Optional[str]
    options: Dict[str, Any]
    input: Dict[str, Any]
    output: Dict[str, Any]
    metadata: Dict[str, Any]
    security: Dict[str, Any]
    conflicts: List[str] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Route:
    provider: str
    adapter: str
    capability: str
    operation_mode: str
    model: Optional[str]
    reason: str
    config: Dict[str, Any]
    credentials: Dict[str, Any]
    endpoint: Optional[str]
    timeout_ms: int
    retries: int
    protected: bool = False


@dataclass
class AdapterResult:
    data: Any
    provider_request_id: Optional[str] = None
    usage: Any = None
    extensions: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PlanOutcome:
    """Result of walking a route plan: a success, or the error that ended it."""

    attempts: List[Dict[str, Any]]
    route: Optional[Route] = None
    index: int = 0
    result: Optional[AdapterResult] = None
    error: Optional[RouterError] = None
    exhausted: bool = False


def _deep_merge(base: Mapping[str, Any], overlay: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    merged = copy.deepcopy(dict(base))
    if not isinstance(overlay, Mapping):
        return merged
    for key, value in overlay.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _as_dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.strip().lower() in {"true", "1", "yes", "on"}:
            return True
        if value.strip().lower() in {"false", "0", "no", "off"}:
            return False
    return default


def _safe_int(value: Any, default: int, minimum: int = 0, maximum: Optional[int] = None) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _canonical_provider(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    provider = str(value).strip().lower().replace("-", "_")
    return PROVIDER_ALIASES.get(provider, provider)


def _canonical_capability(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    capability = str(value).strip().lower().replace("-", "_")
    return CAPABILITY_ALIASES.get(capability, capability)


def _normalize_timeout(value: Any, default_ms: int, max_ms: int, *, legacy_seconds: bool = False) -> int:
    if value in (None, ""):
        return min(default_ms, max_ms)
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return min(default_ms, max_ms)
    if timeout <= 0:
        return min(default_ms, max_ms)
    # Only the legacy `timeout` alias carries the seconds heuristic (spec 8.4);
    # canonical `timeout_ms` is always milliseconds.
    if legacy_seconds and timeout <= 600:
        timeout *= 1000
    return min(int(timeout), max_ms)


def _thaw(value: Any) -> Any:
    """Deep-copy runtime-frozen mappings/tuples into plain dicts/lists."""

    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


def _safe_exception(error: Exception) -> Tuple[str, str]:
    status_code = getattr(error, "status_code", None)
    response = getattr(error, "response", None)
    if status_code is None and response is not None:
        status_code = getattr(response, "status_code", None)
    error_class, message = _classify_exception(error, status_code)
    # Classification only: provider error text and response bodies can echo
    # prompts or secrets, so neither is ever logged.
    try:
        print(f"[machina-ai] provider error status={status_code if type(status_code) is int else None} class={error_class}")
    except Exception:  # logging must never mask the original failure
        pass
    return error_class, message


def _classify_exception(error: Exception, status_code: Any) -> Tuple[str, str]:
    name = error.__class__.__name__.lower()
    if isinstance(error, TimeoutError) or "timeout" in name or status_code == 408:
        return "provider_timeout", "The provider did not respond before the route timeout."
    if status_code == 429 or "ratelimit" in name or "rate_limit" in name or "too many" in str(error).lower():
        return "provider_rate_limited", "The provider rate limit was reached."
    if status_code in {401, 402, 403} or "auth" in name or "permission" in name or "unauthorized" in str(error).lower():
        return "provider_authentication", "The provider rejected the configured credential."
    if status_code == 413 or "contenttoolarge" in name or "content_filter" in name:
        return "provider_content_rejected", "The provider rejected the request content."
    if status_code in {400, 404, 422}:
        return "invalid_request", "The provider rejected the request parameters."
    if status_code in {500, 502, 503, 504} or "connection" in name or "unavailable" in str(error).lower():
        return "provider_unavailable", "The provider is temporarily unavailable."
    return "internal_adapter_error", "The selected provider adapter failed."


def _content_from_response(response: Any) -> Any:
    if response is None:
        return ""
    if isinstance(response, str):
        return response
    if isinstance(response, Mapping):
        if "content" in response:
            return response.get("content")
        if "text" in response:
            return response.get("text")
    content = getattr(response, "content", None)
    if content is not None:
        return content
    text = getattr(response, "text", None)
    if text is not None:
        return text
    return str(response)


def _chat_data(content: Any, *, finish_reason: Optional[str] = "stop", citations: Optional[List[Any]] = None, tool_calls: Optional[List[Any]] = None, extensions: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    return {
        "role": "assistant",
        "content": content,
        "finish_reason": finish_reason,
        "citations": list(citations or []),
        "tool_calls": list(tool_calls or []),
        "provider_extensions": dict(extensions or {}),
    }


class RuntimeFacade:
    """Tolerant interface over optional server-injected runtime services."""

    def __init__(self, candidate: Any = None):
        self.raw = candidate

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        target = getattr(self.raw, name, None) if self.raw is not None else None
        if callable(target):
            return target(*args, **kwargs)
        return None

    def config(self) -> Dict[str, Any]:
        def layered(value: Mapping[str, Any]) -> Dict[str, Any]:
            # Runtime-injected configs (RouterRuntimeServices.config) arrive frozen
            # (MappingProxyType/tuples) and already layer-merged; thaw before merging.
            value = _thaw(value)
            layer_names = ("repository", "project", "organization", "runtime")
            if not any(isinstance(value.get(name), Mapping) for name in layer_names):
                return dict(value)
            merged: Dict[str, Any] = {}
            for name in layer_names:
                merged = _deep_merge(merged, _as_dict(value.get(name)))
            return merged

        if self.raw is None:
            return {}
        value = getattr(self.raw, "config", None)
        if callable(value):
            for key in ("machina_ai", "machina-ai", None):
                try:
                    result = value(key) if key is not None else value()
                except (TypeError, KeyError):
                    continue
                if isinstance(result, Mapping):
                    if key is None:
                        return layered(_as_dict(result.get("machina_ai") or result.get("machina-ai") or result))
                    return layered(result)
        if isinstance(value, Mapping):
            return layered(_as_dict(value.get("machina_ai") or value.get("machina-ai") or value))
        return {}

    def scope(self) -> Dict[str, Any]:
        value = getattr(self.raw, "scope", None) if self.raw is not None else None
        if callable(value):
            try:
                value = value()
            except TypeError:
                value = None
        return _as_dict(value)

    def trusted_headers(self, incoming: Optional[Mapping[str, Any]] = None) -> Mapping[str, Any]:
        value = getattr(self.raw, "trusted_headers", None) if self.raw is not None else None
        if callable(value):
            try:
                value = value()
            except TypeError:
                try:
                    value = value(dict(incoming or {}))
                except TypeError:
                    value = None
        incoming = incoming or {}
        if isinstance(value, Mapping):
            return {
                key: (incoming.get(key) if marker is True else marker)
                for key, marker in value.items()
                if key in incoming or marker is not True
            }
        if isinstance(value, (set, list, tuple)):
            return {key: incoming[key] for key in value if key in incoming}
        return {}

    def resolve_vertex_auth(self) -> Dict[str, Any]:
        """Return the operator-bound Vertex pair; never the environment or ADC.

        The runtime authorizes the operator's vault references and scope itself.
        Nothing is passed, so no caller value can steer the lookup, and a failed
        call is not retried with another shape. Runtime error text may carry
        secret material, so it is dropped rather than chained or logged.
        """
        target = getattr(self.raw, "resolve_vertex_auth", None) if self.raw is not None else None
        pair: Any = None
        if callable(target):
            try:
                pair = target()
            except Exception:
                pair = None
        if not isinstance(pair, Mapping) or set(pair) != {"credential", "project"}:
            raise RouterError(
                "credential_missing" if not pair else "credential_invalid",
                "The operator-bound Vertex credential is not available for this runtime.",
                details={"vault_bound": True},
            )
        credential, project = pair.get("credential"), pair.get("project")
        credential_valid = isinstance(credential, str) and bool(credential.strip())
        if isinstance(credential, Mapping):
            def present(field: str) -> bool:
                value = credential.get(field)
                return bool(value.strip()) if isinstance(value, str) else (
                    field == "credential_source" and isinstance(value, Mapping) and bool(value)
                )

            required = {
                "service_account": ("private_key", "client_email", "token_uri"),
                "external_account": ("audience", "subject_token_type", "token_url", "credential_source"),
            }.get(credential.get("type"))
            credential_valid = required is not None and all(present(field) for field in required)
        if not (credential_valid and isinstance(project, str) and project.strip()):
            raise RouterError("credential_invalid", "The operator-bound Vertex credential is invalid.", details={"vault_bound": True})
        return {"credential": credential, "project": project}

    def adapter(self, provider: str) -> Any:
        result = self._call("adapter", provider)
        if result is None:
            result = self._call("get_adapter", provider)
        return result

    def delegate(self, connector: str, command: str, payload: Mapping[str, Any]) -> Any:
        # The server injects `machina_delegate` (bound RouterRuntimeServices.delegate)
        # into the module namespace; prefer it, then the runtime object's own method.
        handlers: List[Any] = []
        module_delegate = globals().get("machina_delegate")
        if callable(module_delegate):
            handlers.append(module_delegate)
        raw_delegate = getattr(self.raw, "delegate", None) if self.raw is not None else None
        if callable(raw_delegate) and all(raw_delegate is not handler and raw_delegate != handler for handler in handlers):
            handlers.append(raw_delegate)
        if not handlers:
            return None
        last_error: Optional[Exception] = None
        for handler in handlers:
            # Runtime contract first: delegate(target_name, request_data, command=command).
            attempts = (
                lambda h=handler: h(connector, dict(payload), command=command),
                lambda h=handler: h(connector=connector, command=command, params=dict(payload)),
                lambda h=handler: h(connector, command, dict(payload)),
                lambda h=handler: h({"connector": connector, "command": command, "params": dict(payload)}),
            )
            for attempt in attempts:
                try:
                    return attempt()
                except TypeError as error:
                    last_error = error
        if last_error:
            raise last_error
        return None

    def task_call(self, action: str, payload: Mapping[str, Any]) -> Any:
        if self.raw is None:
            return None
        service = getattr(self.raw, "task", None) or getattr(self.raw, "tasks", None)
        if service is None:
            return None
        if callable(service):
            try:
                return service(action, dict(payload))
            except TypeError:
                try:
                    return service(action=action, payload=dict(payload))
                except TypeError:
                    pass
        method = getattr(service, action, None)
        if callable(method):
            return method(dict(payload))
        # RouterTaskStore contract: ownership ledger with create/get/list/update/delete.
        data = _as_dict(payload)
        task_id = data.get("task_id")
        try:
            if action == "authorize" and callable(getattr(service, "get", None)):
                if not task_id:
                    return {"authorized": False}
                record = service.get(str(task_id))
                return {"authorized": bool(record)}
            if action == "record" and callable(getattr(service, "create", None)):
                if not task_id:
                    return None
                provider = str(data.get("provider") or "unknown")
                route_identity = str(data.get("route") or f"{provider}:{data.get('model') or '-'}:video")
                metadata = {key: value for key, value in data.items() if key not in {"task_id", "provider", "route"}}
                service.create(str(task_id), route=route_identity, provider=provider, metadata=metadata)
                return {"recorded": True}
        except Exception:
            return {"authorized": False} if action == "authorize" else None
        return None

    def circuit_allow(self, route_id: str) -> bool:
        if self.raw is None:
            return True
        service = getattr(self.raw, "circuit", None)
        if service is None:
            return True
        if callable(service):
            try:
                result = service("allow", route_id)
            except TypeError:
                result = service(action="allow", route_id=route_id)
            return result is not False
        method = getattr(service, "allow", None)
        if callable(method):
            return method(route_id) is not False
        # RouterCircuitStore contract: before_request raises when the circuit is open.
        before = getattr(service, "before_request", None)
        if callable(before):
            try:
                before(route_id)
                return True
            except Exception:
                return False
        return True

    def circuit_record(self, route_id: str, success: bool, error_class: Optional[str] = None) -> None:
        if self.raw is None:
            return
        service = getattr(self.raw, "circuit", None)
        if service is None:
            return
        try:
            if callable(service):
                service("record", route_id, success=success, error_class=error_class)
                return
            record = getattr(service, "record", None)
            if callable(record):
                record(route_id, success=success, error_class=error_class)
                return
            # RouterCircuitStore contract.
            target = getattr(service, "record_success" if success else "record_failure", None)
            if callable(target):
                target(route_id)
        except Exception:
            return


class RequestNormalizer:
    def __init__(self, config: Mapping[str, Any], runtime: RuntimeFacade):
        self.config = config
        self.runtime = runtime

    def _extract(self, canonical: str, sources: Sequence[Tuple[str, Mapping[str, Any]]], conflicts: List[str]) -> Any:
        aliases = FIELD_ALIASES.get(canonical, ())
        hits: List[Tuple[str, str, Any]] = []
        # Scan every source so cross-source conflicts are recorded (spec 8.1);
        # precedence stays first-source-wins, canonical before aliases per source.
        for source_name, source in sources:
            if canonical in source and source.get(canonical) not in (None, ""):
                hits.append((source_name, canonical, source.get(canonical)))
            for alias in aliases:
                if alias in source and source.get(alias) not in (None, ""):
                    hits.append((source_name, alias, source.get(alias)))
        if not hits:
            return None
        chosen_source = hits[0][0]
        same_source = [hit for hit in hits if hit[0] == chosen_source]
        chosen = same_source[0]
        for _, alias, value in same_source[1:]:
            if value != chosen[2]:
                conflicts.append(f"{canonical}:{chosen[1]}!={alias}")
        for later_name, alias, value in hits[len(same_source):]:
            if value != chosen[2]:
                conflicts.append(f"{canonical}:{chosen_source}!={later_name}.{alias}")
        return chosen[2]

    def normalize(self, command: str, params: Optional[Mapping[str, Any]]) -> NormalizedRequest:
        raw = _as_dict(params)
        nested_params = _as_dict(raw.get("params"))
        headers = {key: value for key, value in _as_dict(raw.get("headers")).items() if key in HEADER_FIELDS}
        trusted_headers = {key: value for key, value in self.runtime.trusted_headers(headers).items() if key in HEADER_FIELDS}
        path_attributes = {key: value for key, value in _as_dict(raw.get("path_attribute")).items() if key in PATH_FIELDS}
        sources: List[Tuple[str, Mapping[str, Any]]] = [
            ("top_level", raw),
            ("params", nested_params),
            ("trusted_headers", trusted_headers),
            ("headers", headers),
            ("path_attribute", path_attributes),
        ]
        conflicts: List[str] = []
        canonical_command = str(raw.get("command") or command or "").strip()
        if canonical_command not in COMMANDS:
            raise RouterError("invalid_request", "The requested router command is not recognized.")
        inferred_capability, default_mode = COMMANDS[canonical_command]
        capability = _canonical_capability(raw.get("capability")) or inferred_capability
        operation_mode = str(raw.get("operation_mode") or default_mode).strip().lower()
        if canonical_command == "invoke_embedding" and operation_mode not in {"factory", "execute"}:
            raise RouterError("invalid_request", "invoke_embedding operation_mode must be factory or execute.")
        if canonical_command != "invoke_embedding":
            operation_mode = default_mode

        policy = _as_dict(self.config.get("policy"))
        profile = str(raw.get("profile") or nested_params.get("profile") or policy.get("default_profile") or "balanced").strip().lower()
        provider = _canonical_provider(raw.get("provider") or nested_params.get("provider"))
        model = self._extract("model", sources, conflicts)
        model = str(model).strip() if model not in (None, "") else None

        options = _as_dict(raw.get("options"))
        option_fields = (
            "temperature", "max_tokens", "max_output_tokens", "response_format", "stream", "seed",
            "language", "language_code", "voice", "voice_id", "output_format", "operation", "task_id",
            "poll_after_ms", "grounding", "search", "tools", "dimensions", "aspect_ratio", "duration",
            "negative_prompt", "idempotency_key", "provider_options", "input_kind", "size", "quality", "style",
            "strict_image", "image_size", "priority_paygo",
        )
        for field_name in option_fields:
            value = self._extract(field_name, sources, conflicts)
            if value is not None and field_name not in options:
                options[field_name] = value
        self._extract("timeout_ms", sources, conflicts)  # conflict telemetry only
        timeout_value: Any = None
        timeout_is_legacy = False
        for _, source in sources:
            if source.get("timeout_ms") not in (None, ""):
                timeout_value = source.get("timeout_ms")
                break
            if source.get("timeout") not in (None, ""):
                timeout_value = source.get("timeout")
                timeout_is_legacy = True
                break
        options["timeout_ms"] = _normalize_timeout(
            timeout_value,
            _safe_int(policy.get("default_timeout_ms"), 30000),
            _safe_int(policy.get("max_timeout_ms"), 120000),
            legacy_seconds=timeout_is_legacy,
        )
        # Callers may shorten the whole invocation, never relax runtime policy.
        # Unlike the per-attempt timeout, this budget includes retries/fallbacks.
        for _, source in sources:
            if "total_deadline_ms" not in options and "total_deadline_ms" in source:
                options["total_deadline_ms"] = source["total_deadline_ms"]
        if "total_deadline_ms" in options:
            value = options["total_deadline_ms"]
            if type(value) is not int or value <= 0:
                raise RouterError("invalid_request", "total_deadline_ms must be a positive integer in milliseconds.")
        if "priority_paygo" in options and not isinstance(options["priority_paygo"], bool):
            raise RouterError("unsupported_option", "priority_paygo must be a boolean.")
        if _as_bool(options.get("stream")):
            raise RouterError("unsupported_option", "Streaming is not supported by the v1 router contract.")

        input_data = _as_dict(raw.get("input"))
        for field_name in ("messages", "prompt", "texts", "text", "input", "audio_path", "image_paths", "image_path", "url", "audio_url", "image_url"):
            value = self._extract(field_name, sources, conflicts)
            if value is not None and field_name not in input_data:
                input_data[field_name] = value
        if "audio_path" not in input_data:
            input_data["audio_path"] = self._extract("audio_path", sources, conflicts)
        audio = input_data.get("audio_path")
        if isinstance(audio, Sequence) and not isinstance(audio, (str, bytes)):
            input_data["audio_path"] = audio[0] if audio else None
        if "image_paths" not in input_data:
            images = self._extract("image_paths", sources, conflicts)
            if images is not None:
                input_data["image_paths"] = images if isinstance(images, list) else [images]
        if canonical_command == "edit_image":
            options.setdefault("operation", "edit")
        if canonical_command == "embed_query":
            options["input_kind"] = "query"
        if canonical_command == "embed_documents":
            options["input_kind"] = "documents"

        security: Dict[str, Any] = {}
        security_sources: List[Tuple[str, Mapping[str, Any]]] = [
            ("trusted_headers", trusted_headers),
            ("top_level", raw),
            ("params", nested_params),
            ("headers", headers),
        ]
        for field_name in SECURITY_FIELDS | {"project", "organization", "location"}:
            value = self._extract(field_name, security_sources, conflicts)
            if value not in (None, ""):
                security[field_name] = value
        if trusted_headers.get("api_key") or trusted_headers.get("credential"):
            security["_credential_trusted"] = True

        return NormalizedRequest(
            command=canonical_command,
            capability=capability,
            operation_mode=operation_mode,
            profile=profile,
            provider=provider,
            model=model,
            options=options,
            input=input_data,
            output=_as_dict(raw.get("output")),
            metadata=_as_dict(raw.get("metadata")),
            security=security,
            conflicts=conflicts,
            raw=raw,
        )


class MediaSecurity:
    def __init__(self, config: Mapping[str, Any]):
        self.config = config
        media = _as_dict(config.get("media"))
        roots = list(media.get("allowed_roots") or [])
        env_root = os.getenv("MACHINA_WORK_DIR")
        if env_root:
            roots.append(env_root)
        if not roots:
            roots.append(os.getcwd())
        self.roots = [Path(root).expanduser().resolve() for root in roots]
        self.max_bytes = _safe_int(media.get("max_input_bytes"), 25 * 1024 * 1024, minimum=1)

    def local_input(self, raw_path: Any, expected_prefix: Optional[str] = None) -> Path:
        if not raw_path or not isinstance(raw_path, (str, os.PathLike)):
            raise RouterError("input_file_invalid", "A valid local media path is required.")
        path = Path(raw_path).expanduser().resolve()
        if not any(path == root or root in path.parents for root in self.roots):
            raise RouterError("input_file_invalid", "The media path is outside the approved work directory.")
        if not path.is_file():
            raise RouterError("input_file_invalid", "The media input file does not exist.")
        if path.stat().st_size > self.max_bytes:
            raise RouterError("input_file_invalid", "The media input exceeds the configured size limit.")
        mime, _ = mimetypes.guess_type(path.name)
        if expected_prefix and mime and not mime.startswith(expected_prefix):
            raise RouterError("input_file_invalid", "The media input type is not accepted for this operation.")
        return path

    def output_path(self, requested: Any, suffix: str, prefix: str) -> Path:
        root = self.roots[0]
        root.mkdir(parents=True, exist_ok=True)
        if requested:
            path = Path(str(requested)).expanduser().resolve()
            if not any(path == allowed or allowed in path.parents for allowed in self.roots):
                raise RouterError("input_file_invalid", "The output path is outside the approved work directory.")
            path.parent.mkdir(parents=True, exist_ok=True)
            return path
        name = f"{SAFE_FILENAME.sub('-', prefix).strip('-') or 'artifact'}-{uuid.uuid4().hex}{suffix}"
        return root / name

    def remote_url(self, raw_url: Any) -> str:
        policy = _as_dict(self.config.get("policy"))
        if not _as_bool(policy.get("allow_remote_media")):
            raise RouterError("policy_endpoint_not_allowed", "Remote media inputs are disabled by runtime policy.")
        parsed = urlparse(str(raw_url or ""))
        allowed_schemes = set(_as_dict(self.config.get("media")).get("allowed_schemes") or ["https"])
        if parsed.scheme not in allowed_schemes or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise RouterError("policy_endpoint_not_allowed", "The remote media URL is not allowed.")
        allowed_hosts = set(policy.get("allowed_remote_media_hosts") or [])
        if parsed.hostname not in allowed_hosts:
            raise RouterError("policy_endpoint_not_allowed", "The remote media host is not allowlisted.")
        _reject_unsafe_host(parsed.hostname)
        return parsed.geturl()


def _reject_unsafe_host(hostname: str) -> None:
    lowered = hostname.strip().lower().rstrip(".")
    if lowered in {"localhost", "metadata.google.internal"}:
        raise RouterError("policy_endpoint_not_allowed", "The endpoint host is not allowed.")
    try:
        addresses = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        raise RouterError("policy_endpoint_not_allowed", "The endpoint host could not be validated.")
    for address in addresses:
        ip_text = address[4][0]
        ip = ipaddress.ip_address(ip_text)
        if ip.is_loopback or ip.is_link_local or ip.is_private or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise RouterError("policy_endpoint_not_allowed", "The endpoint resolves to a protected network address.")


def _zdr_requested(conf: Mapping[str, Any]) -> bool:
    return conf.get("adapter") == "vercel_gateway" and _as_bool(conf.get("zero_data_retention"))


def _gateway_receipt(conf: Mapping[str, Any], upstream_model: Any = None, upstream_provider: Any = None) -> Dict[str, Any]:
    """Sanitized gateway identity for receipts and health.

    `zdr_mode` is only what this router asks for. Team-wide ZDR, plan
    entitlement and account-side BYOK live on the Vercel account and are not
    visible from here, so they are reported unknown rather than guessed.
    The upstream fields are what the gateway response reported, never the
    route the router requested; absent means unknown.
    """
    return {
        "zdr_mode": "requested" if _zdr_requested(conf) else "not_requested",
        "gateway": {
            "backend": "vercel_ai_gateway",
            "zdr_effective": "unknown",
            "upstream_provider": upstream_provider,
            "upstream_model": upstream_model,
        },
    }


def _validate_endpoint(endpoint: str, allowed_hosts: Iterable[str], *, protected: bool = False) -> str:
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise RouterError("policy_endpoint_not_allowed", "The provider endpoint is not allowed.")
    allowed = set(allowed_hosts)
    if protected:
        return endpoint.rstrip("/")
    if parsed.hostname not in allowed:
        raise RouterError("policy_endpoint_not_allowed", "The provider endpoint host is not allowlisted.")
    _reject_unsafe_host(parsed.hostname)
    return endpoint.rstrip("/")


class PolicyEngine:
    def __init__(self, config: Mapping[str, Any], runtime: RuntimeFacade):
        self.config = config
        self.runtime = runtime

    def _provider_config(self, provider: str) -> Dict[str, Any]:
        providers = _as_dict(self.config.get("providers"))
        conf = _as_dict(providers.get(provider))
        if provider == "nvidia_nim" and os.getenv("NVIDIA_NIM_CHAT_BASE_URL"):
            conf["enabled"] = True
        if not conf:
            raise RouterError("policy_provider_not_allowed", "The requested provider is not configured.")
        if not _as_bool(conf.get("enabled")):
            raise RouterError("policy_provider_not_allowed", "The requested provider is disabled by runtime policy.")
        return conf

    def _profile_candidate(self, request: NormalizedRequest) -> Tuple[Dict[str, Any], str, bool]:
        """Resolve a route candidate per spec 12.1/13: family and capability remaps
        apply before profile resolution; a profile remap applies only when it carries
        an entry for the request's capability or is itself a direct provider candidate.

        Returns (candidate, reason, prefer_candidate_model).
        """
        remaps = _as_dict(self.config.get("remaps"))
        if request.model:
            family_remap = _as_dict(_as_dict(remaps.get("families")).get(request.model))
            if family_remap.get("provider"):
                # The requested "model" is an abstract family alias; the remap's own
                # model must win over the alias string.
                return family_remap, f"remap:family:{request.model}", True
        capability_remap = _as_dict(_as_dict(remaps.get("capabilities")).get(request.capability))
        if capability_remap.get("provider"):
            return capability_remap, f"remap:capability:{request.capability}", False
        profile_remap = _as_dict(_as_dict(remaps.get("profiles")).get(request.profile))
        if profile_remap:
            entry = _as_dict(profile_remap.get(request.capability))
            if entry.get("provider"):
                return entry, f"remap:profile:{request.profile}", False
            if profile_remap.get("provider"):
                return dict(profile_remap), f"remap:profile:{request.profile}", False
        profile = _as_dict(_as_dict(self.config.get("profiles")).get(request.profile))
        candidates = profile.get(request.capability)
        if isinstance(candidates, list) and candidates:
            # Ordered profiles may carry a compatibility candidate. Skip an
            # unavailable primary before invocation, but leave the final entry
            # for route() so existing typed failures remain unchanged.
            for candidate in candidates[:-1]:
                candidate = _as_dict(candidate)
                provider = _canonical_provider(candidate.get("provider"))
                conf = _as_dict(_as_dict(self.config.get("providers")).get(provider))
                if not provider or not _as_bool(conf.get("enabled")):
                    continue
                allowed_models = self._allowed_models(provider, conf, request.capability)
                if request.model and allowed_models and request.model not in allowed_models:
                    continue
                # A vault-bound candidate counts as available; it resolves only
                # once selected, never here.
                if not self._vault_binding(provider, conf):
                    credential = self._read_env(conf, "credential") or self._read_env(conf, "api_key")
                    # A missing credential must not quietly hand a ZDR route's traffic
                    # to a candidate with weaker retention; route() fails it typed.
                    if _as_bool(conf.get("require_credential")) and not credential and not _zdr_requested(conf):
                        continue
                return candidate, f"profile:{request.profile}", False
            return _as_dict(candidates[-1]), f"profile:{request.profile}", False
        defaults = _as_dict(_as_dict(self.config.get("defaults")).get(request.capability))
        if defaults:
            return defaults, f"default:{request.capability}", False
        raise RouterError("unsupported_capability", "No allowed route is configured for this capability.")

    def _vault_binding(self, provider: str, conf: Mapping[str, Any]) -> bool:
        if not any(name in conf for name in VAULT_BINDING_FIELDS):
            return False
        refs = [conf.get(name) for name in VAULT_BINDING_FIELDS[:2]]
        scopes = conf.get("vault_scope_allowlist")
        complete = (
            all(isinstance(ref, str) and ref.strip() for ref in refs)
            and isinstance(scopes, (list, tuple)) and bool(scopes)
            and all(isinstance(scope, Mapping) and scope for scope in scopes)
        )
        # Partial or unsupported bindings fail closed instead of reverting to env.
        if provider != "vertex_ai" or not complete:
            raise RouterError(
                "credential_invalid",
                "The operator vault binding for this provider is incomplete or unsupported.",
                details={"vault_bound": True},
            )
        return True

    def _reject_caller_auth(self, request: NormalizedRequest) -> None:
        raw = request.raw
        headers = _as_dict(raw.get("headers"))
        sources = (
            raw,
            _as_dict(raw.get("params")),
            headers,
            self.runtime.trusted_headers(headers),
            request.options,
            _as_dict(request.options.get("provider_options")),
        )
        for source in sources:
            if any(str(key).strip().lower().replace("-", "_") in VAULT_CALLER_FIELDS for key in source):
                raise RouterError("policy_credential_not_allowed", "This route credential is controlled by runtime policy.")

    def _read_env(self, conf: Mapping[str, Any], field_name: str) -> Any:
        direct = conf.get(field_name)
        if direct not in (None, ""):
            return _bare_credential(field_name, direct)
        env_name = conf.get(f"{field_name}_env") or conf.get(f"{field_name}_ref")
        if env_name and os.getenv(str(env_name)) not in (None, ""):
            return _bare_credential(field_name, os.getenv(str(env_name)))
        for alias in conf.get(f"{field_name}_env_aliases") or []:
            if os.getenv(str(alias)) not in (None, ""):
                return _bare_credential(field_name, os.getenv(str(alias)))
        return None

    def _allowed_models(self, provider: str, conf: MutableMapping[str, Any], capability: str) -> List[str]:
        allowed = list(_as_dict(conf.get("allowed_models")).get(capability) or [])
        env_name = conf.get("allowed_models_env")
        if env_name and os.getenv(str(env_name)):
            env_models = [item.strip() for item in os.getenv(str(env_name), "").split(",") if item.strip()]
            allowed = env_models
        default_model = self._read_env(conf, "model")
        if default_model and not allowed:
            allowed = [str(default_model)]
        return allowed

    def route(
        self,
        request: NormalizedRequest,
        candidate: Optional[Mapping[str, Any]] = None,
        reason: Optional[str] = None,
        *,
        prefer_candidate_model: bool = False,
    ) -> Route:
        if candidate is None:
            if request.provider:
                candidate = {"provider": request.provider, "model": request.model}
                reason = "explicit_provider"
            else:
                candidate, reason, prefer_candidate_model = self._profile_candidate(request)
        candidate = _as_dict(candidate)
        provider = _canonical_provider(candidate.get("provider"))
        if not provider:
            raise RouterError("unsupported_capability", "The selected route does not identify a provider.")
        conf = self._provider_config(provider)
        allowed_models = self._allowed_models(provider, conf, request.capability)
        if prefer_candidate_model:
            # Fallback/family-remap candidates run with their own configured model;
            # a caller-pinned model must not leak across providers.
            model = candidate.get("model") or self._read_env(conf, "model")
        else:
            model = request.model or candidate.get("model") or self._read_env(conf, "model")
        if model is not None:
            model = str(model)
        if allowed_models and model not in allowed_models:
            raise RouterError("policy_model_not_allowed", "The selected model is not allowed for this runtime.")
        if not allowed_models and request.capability != "management":
            raise RouterError("unsupported_capability", "The provider is not enabled for this capability.")
        if request.capability == "embedding" and provider == "groq":
            raise RouterError("unsupported_capability", "Groq does not provide embeddings through this router.")

        policy = _as_dict(self.config.get("policy"))
        protected = _as_bool(conf.get("protected"))
        zdr = False
        if conf.get("adapter") == "vercel_gateway":
            zdr = self._gateway_policy(request, conf)
            if zdr:
                # A ZDR route never falls back: every fallback would be a
                # retention downgrade the operator did not choose.
                protected = True
                conf["fail_closed"] = True
        supplied_endpoint = request.security.get("endpoint") or request.security.get("base_url")
        callback_url = request.security.get("callback_url")
        if callback_url and callback_url not in set(policy.get("allowed_callback_urls") or []):
            raise RouterError("policy_endpoint_not_allowed", "The callback URL is not allowlisted by runtime policy.")
        if provider in FIXED_PROVIDER_ENDPOINTS and supplied_endpoint:
            raise RouterError("policy_endpoint_not_allowed", "This route endpoint is fixed by connector policy.")
        if protected and supplied_endpoint:
            raise RouterError("policy_endpoint_not_allowed", "This route endpoint is controlled by runtime policy.")
        endpoint = FIXED_PROVIDER_ENDPOINTS.get(provider) or self._read_env(conf, "endpoint")
        if supplied_endpoint:
            if not _as_bool(policy.get("allow_custom_base_url")):
                raise RouterError("policy_endpoint_not_allowed", "Caller-supplied provider endpoints are disabled.")
            endpoint = supplied_endpoint
        if endpoint:
            endpoint = _validate_endpoint(
                str(endpoint),
                policy.get("allowed_endpoint_hosts") or [],
                protected=protected or (not supplied_endpoint),
            )

        # A vault binding owns this route's auth: caller values are refused even
        # when workflow credentials are allowed, and the environment is never read.
        bound = self._vault_binding(provider, conf)
        if bound:
            self._reject_caller_auth(request)
        credential = None if bound else (self._read_env(conf, "credential") or self._read_env(conf, "api_key"))
        request_credential = request.security.get("api_key") or request.security.get("credential")
        if (provider == "cerebras" or zdr or _as_bool(conf.get("reject_request_credentials"))) and request_credential:
            raise RouterError("policy_credential_not_allowed", "This route credential is controlled by runtime policy.")
        if request_credential:
            trusted = _as_bool(request.security.get("_credential_trusted"))
            allowed = _as_bool(policy.get("allow_workflow_credentials"))
            # Whether a supplied credential was accepted, and if not why, is
            # otherwise invisible: a refused one silently leaves the configured
            # value in place and the provider blames the key. Names and flags
            # only, never values.
            try:
                print(
                    f"[machina-ai] workflow credential for {provider}: "
                    f"trusted={trusted} allow_workflow_credentials={allowed} "
                    f"env_credential_present={bool(credential)}"
                )
            except Exception:
                pass
            if trusted or allowed:
                # An allowed workflow credential outranks the environment. The
                # pod environment is baked when the project is provisioned, so
                # a key rotated or added since is stale there while the vault —
                # which is what a workflow context-variable resolves against —
                # is current. Preferring the environment made that staleness
                # invisible: the provider reports a bad key for a credential the
                # operator had just saved correctly.
                credential = request_credential
            elif not credential:
                raise RouterError("credential_missing", "Workflow-supplied credentials are disabled by runtime policy.")
        if not credential and not bound and _as_bool(conf.get("require_credential")):
            raise RouterError("credential_missing", "The provider credential is not configured for this runtime.")
        credentials = {
            "api_key": credential,
            "credential": credential,
            "project": None if bound else (self._read_env(conf, "project") or request.security.get("project")),
            "organization": self._read_env(conf, "organization") or request.security.get("organization"),
            "deployment": self._read_env(conf, "deployment"),
            "api_version": self._read_env(conf, "api_version") or conf.get("api_version"),
            "location": self._read_env(conf, "location") or conf.get("location") or request.security.get("location"),
        }
        if request.options.get("priority_paygo"):
            if request.capability != "chat" or provider != "vertex_ai":
                raise RouterError("unsupported_option", "priority_paygo is supported only for Vertex AI chat routes.")
            if str(credentials.get("location") or "global").strip().lower() != "global":
                raise RouterError("unsupported_option", "priority_paygo requires the Vertex AI global location.")
        if request.security.get("deployment") and not credentials["deployment"]:
            if protected:
                raise RouterError("policy_endpoint_not_allowed", "This deployment is controlled by runtime policy.")
            credentials["deployment"] = request.security.get("deployment")
        if request.security.get("api_version") and not credentials["api_version"]:
            credentials["api_version"] = request.security.get("api_version")
        if bound:
            # Resolved last, after every policy gate, exactly once per route.
            auth = self.runtime.resolve_vertex_auth()
            credentials.update(api_key=auth["credential"], credential=auth["credential"], project=auth["project"])

        adapter_name = str(conf.get("adapter") or provider)
        timeout_ms = _safe_int(request.options.get("timeout_ms"), 30000, minimum=1, maximum=_safe_int(policy.get("max_timeout_ms"), 120000))
        retries = _safe_int(conf.get("retries", policy.get("max_retries", 0)), 0, minimum=0, maximum=5)
        return Route(
            provider=provider,
            adapter=adapter_name,
            capability=request.capability,
            operation_mode=request.operation_mode,
            model=model,
            reason=str(reason or "policy"),
            config=conf,
            credentials=credentials,
            endpoint=endpoint,
            timeout_ms=timeout_ms,
            retries=retries,
            protected=protected,
        )

    @staticmethod
    def _gateway_policy(request: NormalizedRequest, conf: MutableMapping[str, Any]) -> bool:
        """Apply operator-owned gateway policy; return whether ZDR is requested."""
        sources = (request.options, request.raw, _as_dict(request.raw.get("params")))
        if any(key in source for source in sources for key in GATEWAY_POLICY_FIELDS):
            raise RouterError("unsupported_option", "Gateway provider options are controlled by runtime policy.")
        zdr = _zdr_requested(conf)
        conf["zero_data_retention"] = zdr
        if zdr and conf.get("byok"):
            # Vercel does not enforce ZDR on BYOK requests.
            raise RouterError("policy_credential_not_allowed", "BYOK is not allowed while zero data retention is requested.")
        return zdr

    def fallback_candidates(self, route: Route, request: NormalizedRequest) -> List[Tuple[Dict[str, Any], str]]:
        """Return raw fallback candidate specs; routes are built lazily at dispatch
        time so one unbuildable fallback cannot poison a healthy primary."""
        if route.protected and _as_bool(route.config.get("fail_closed", True)):
            return []
        if route.provider == "cerebras" and request.provider:
            return []
        configured = _as_dict(_as_dict(self.config.get("fallbacks")).get(request.capability))
        chain = configured.get(route.provider) or []
        if isinstance(chain, Mapping):
            chain = [chain]
        specs: List[Tuple[Dict[str, Any], str]] = []
        for index, candidate in enumerate(chain if isinstance(chain, (list, tuple)) else []):
            if isinstance(candidate, str):
                candidate = {"provider": candidate}
            candidate = _as_dict(candidate)
            if candidate.get("provider"):
                specs.append((candidate, f"fallback:{route.provider}:{index + 1}"))
        return specs


class ProviderAdapter:
    provider_id = "base"
    capabilities: set = set()
    delegate_connector: Optional[str] = None

    def __init__(self, runtime: RuntimeFacade, media: MediaSecurity):
        self.runtime = runtime
        self.media = media

    def _delegate(self, command: str, route: Route, request: NormalizedRequest) -> Optional[AdapterResult]:
        if not self.delegate_connector:
            return None
        safe_params = {**copy.deepcopy(request.input), **copy.deepcopy(request.options)}
        priority_paygo = safe_params.pop("priority_paygo", None)
        if self.delegate_connector == "google-genai" and command == "invoke_prompt" and route.provider == "vertex_ai":
            safe_params["priority_mode"] = priority_paygo if priority_paygo is not None else False
        if self.delegate_connector == "google-genai" and command == "invoke_prompt":
            # google-genai's prompt factory reads only `timeout` (seconds); send the policy-bounded route deadline.
            safe_params["timeout"] = route.timeout_ms / 1000.0
            if route.provider == "vertex_ai":
                # Vertex factories are governed by InferenceGovernor, which owns retries.
                safe_params["max_retries"] = 0
        if self.delegate_connector == "google-genai" and command == "invoke_search":
            # Existing grounded-search connector uses search_query and seconds.
            safe_params["search_query"] = request.input.get("prompt") or request.input.get("input")
            if not safe_params["search_query"] and request.input.get("messages"):
                safe_params["search_query"] = "\n".join(str(message.get("content", "")) for message in request.input["messages"] if isinstance(message, Mapping))
            safe_params["timeout"] = route.timeout_ms / 1000.0
        safe_params.update({
            "provider": route.provider,
            "model": route.model,
            "model_name": route.model,
            "timeout_ms": route.timeout_ms,
        })
        # Delegate-target connectors read credentials from flat params (for example
        # groq.py params.get("api_key")) as well as headers, so carry both.
        safe_headers: Dict[str, Any] = {}
        if route.credentials.get("api_key"):
            safe_headers["api_key"] = route.credentials["api_key"]
            safe_params["api_key"] = route.credentials["api_key"]
        if route.credentials.get("credential"):
            safe_headers["credential"] = route.credentials["credential"]
            safe_params["credential"] = route.credentials["credential"]
        if route.credentials.get("project"):
            safe_headers["project_id"] = route.credentials["project"]
            safe_params["project_id"] = route.credentials["project"]
        if route.credentials.get("organization"):
            safe_headers["organization"] = route.credentials["organization"]
            safe_params["organization"] = route.credentials["organization"]
        if route.credentials.get("location"):
            safe_params["location"] = route.credentials["location"]
        if request.security.get("callback_url"):
            safe_params["callback_url"] = request.security["callback_url"]
        payload: Dict[str, Any] = {
            **safe_params,
            "params": safe_params,
            "headers": safe_headers,
            "output": copy.deepcopy(request.output),
        }
        task_id = request.options.get("task_id") or request.input.get("task_id")
        if task_id:
            payload["path_attribute"] = {"id": task_id, "task_id": task_id}
        delegated = self.runtime.delegate(self.delegate_connector, command, payload)
        if delegated is None:
            return None
        if isinstance(delegated, Mapping):
            status = delegated.get("status")
            if status is False or str(status).lower() == "error":
                metadata = _as_dict(delegated.get("metadata"))
                raise RouterError(str(metadata.get("error_class") or "internal_adapter_error"), "The delegated provider operation failed.")
            return AdapterResult(
                delegated.get("data"),
                provider_request_id=_as_dict(delegated.get("metadata")).get("provider_request_id"),
                usage=_as_dict(delegated.get("metadata")).get("usage"),
            )
        return AdapterResult(delegated)

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support chat model factories.")

    def invoke_chat(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        model = self.create_chat_model(route, request).data
        messages = request.input.get("messages") or request.input.get("prompt") or request.input.get("input")
        if messages in (None, ""):
            raise RouterError("invalid_request", "Chat execution requires messages or a prompt.")
        try:
            response = model.invoke(messages)
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)
        return AdapterResult(_chat_data(_content_from_response(response)))

    def create_embedding_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support embedding factories.")

    def embed(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        model = self.create_embedding_model(route, request).data
        values = request.input.get("texts") or request.input.get("input") or request.input.get("text")
        if values in (None, ""):
            raise RouterError("invalid_request", "Embedding execution requires input text.")
        try:
            if request.options.get("input_kind") == "query" or isinstance(values, str):
                data = model.embed_query(values if isinstance(values, str) else values[0])
            else:
                data = model.embed_documents(list(values))
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)
        return AdapterResult(data)

    def invoke_search(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        return self.invoke_chat(route, request)

    def invoke_image(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support image generation through the router.")

    def invoke_video(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support video operations through the router.")

    def transcribe(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support transcription through the router.")

    def invoke_tts(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support text to speech through the router.")

    def voice(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support the requested voice operation.")

    def invoke_music(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        raise RouterError("unsupported_capability", "This provider does not support music generation through the router.")


_FEDERATED_TOKEN_URL = "https://sts.googleapis.com/v1/token"
_FEDERATED_IMPERSONATION_PREFIX = "https://iamcredentials.googleapis.com/"
_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def _check_federated_config(info):
    """Reject federated configs that could read arbitrary pod data or reach non-Google hosts.

    The config can arrive from workflow params, so only file token sources and
    Google's own STS / IAM Credentials endpoints are accepted.
    """
    source = info.get("credential_source")
    impersonation = info.get("service_account_impersonation_url")
    if (
        info.get("token_url") != _FEDERATED_TOKEN_URL
        or not isinstance(source, dict)
        or not set(source) <= {"file", "format"}
        or not isinstance(source.get("file"), str)
        or not source["file"].strip()
        or (
            impersonation is not None
            and not (isinstance(impersonation, str) and impersonation.startswith(_FEDERATED_IMPERSONATION_PREFIX))
        )
    ):
        raise ValueError("external_account credential is not an allowed workload identity federation config")


def _google_credentials(info: Dict[str, Any], scopes: Optional[List[str]] = None) -> Any:
    """Build google.auth credentials from a parsed credential config.

    A workload identity federation config (``type: external_account``) is
    built directly from the config; ``google.auth.load_credentials_from_dict``
    is avoided because it resolves the project (token and network calls) while
    building. Any other type takes the service-account path.
    """
    if info.get("type") == "external_account":
        _check_federated_config(info)
        identity_pool = importlib.import_module("google.auth.identity_pool")
        return identity_pool.Credentials.from_info(info, scopes=scopes or [_CLOUD_PLATFORM_SCOPE])
    service_account = importlib.import_module("google.oauth2.service_account")
    if scopes is None:
        return service_account.Credentials.from_service_account_info(info)
    return service_account.Credentials.from_service_account_info(info, scopes=scopes)


def _vertex_service_account_credentials(credential: Any) -> Any:
    """Build google.auth credentials from a router credential.

    Shared by the Gemini (``vertex_ai``) and Claude (``vertex_anthropic``)
    routes, which authenticate to Vertex with the same credential JSON
    (a service-account key or a workload identity federation config).
    Returns ``None`` when nothing is configured (ADC is used) and passes an
    already-built credentials object through unchanged.
    """
    if not credential:
        return None
    if not isinstance(credential, (str, bytes, Mapping)):
        return credential
    try:
        info = json.loads(credential) if isinstance(credential, (str, bytes)) else dict(credential)
        # Unscoped service-account credentials fail token refresh with
        # "invalid_scope" on clients that do not apply default scopes
        # (VertexAIEmbeddings, unlike ChatVertexAI).
        return _google_credentials(info, ["https://www.googleapis.com/auth/cloud-platform"])
    except Exception:
        raise RouterError("credential_invalid", "The configured Vertex credential is invalid.")


_VERTEX_SCHEMA_TYPES = {"array", "boolean", "integer", "number", "object", "string"}


def _vertex_response_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    normalized = copy.deepcopy(schema)

    def normalize(value: Any) -> None:
        if isinstance(value, dict):
            schema_type = value.get("type")
            if isinstance(schema_type, list):
                non_null_types = [item for item in schema_type if item != "null"]
                if (
                    len(schema_type) != 2
                    or len(non_null_types) != 1
                    or schema_type.count("null") != 1
                    or non_null_types[0] not in _VERTEX_SCHEMA_TYPES
                ):
                    raise ValueError(
                        "Vertex structured output supports type arrays only for one JSON Schema type plus null."
                    )
                value["type"] = non_null_types[0]
                value["nullable"] = True
            # Traverse schema positions, not literal enum/default/example data.
            for keyword in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
                children = value.get(keyword)
                if isinstance(children, dict):
                    for nested in children.values():
                        normalize(nested)
            for keyword in (
                "items", "additionalItems", "additionalProperties", "propertyNames",
                "contains", "not", "if", "then", "else", "unevaluatedProperties",
                "unevaluatedItems", "allOf", "anyOf", "oneOf", "prefixItems",
            ):
                normalize(value.get(keyword))
        elif isinstance(value, list):
            for nested in value:
                normalize(nested)

    normalize(normalized)
    return normalized


_VERTEX_RUNNABLE_PROXY_CLASS: Any = None
# Inference entry points and raw clients that would bypass the governed loop.
_UNGOVERNED_MODEL_ATTRIBUTES = {
    "generate", "agenerate", "generate_prompt", "agenerate_prompt",
    "predict", "apredict", "predict_messages", "apredict_messages",
    "client", "async_client", "prediction_client", "async_prediction_client",
}
_STREAM_END = object()


class InferenceGovernor:
    """Runs a factory model's real invocations through the router's route loop.

    Each attempt refreshes the model from the route's factory with only the
    remaining end-to-end budget, replays recorded views, and is subject to the
    same retry, fallback, circuit, and late-result rules as factory setup.
    """

    def __init__(self, router: Any, request: NormalizedRequest, plan: List[Any], start: int, deadline: float):
        self.router = router
        self.request = request
        self.plan = plan
        self.start = start
        self.deadline = deadline
        self.receipt: Optional[Dict[str, Any]] = None

    def run(self, transforms: Tuple[Any, ...], call: Any) -> Any:
        started = time.monotonic()

        def execute(adapter: Any, route: Route) -> AdapterResult:
            failure: Optional[Tuple[str, str, bool]] = None
            try:
                model = adapter.create_chat_model(route, self.request).data
                for name, args, kwargs in transforms:
                    model = getattr(model, name)(*args, **kwargs)
                # Rebuilding and replaying views spend budget, so re-read the
                # deadline; an exhausted budget makes no inference call.
                remaining_s = self.deadline - time.monotonic()
                if remaining_s <= 0:
                    raise RouterError("provider_timeout", "The router invocation deadline was exhausted.")
                # Vertex takes a per-request timeout in seconds; other routes keep
                # the timeout their factory was built with.
                timeout = min(route.timeout_ms / 1000.0, remaining_s) if route.provider == "vertex_ai" else None
                return AdapterResult(call(model, timeout))
            except RouterError as error:
                failure = (error.error_class, error.safe_message, error.transient)
            except Exception as error:
                error_class, message = _safe_exception(error)
                failure = (error_class, message, False)
            # Raised outside the handler so no provider exception is chained.
            raise RouterError(failure[0], failure[1], transient=failure[2])

        outcome = self.router._run_plan(self.request, self.plan, self.deadline, execute, start=self.start)
        extra: Dict[str, Any] = {"execution_phase": "inference"}
        if outcome.error is not None:
            extra["error_class"] = outcome.error.error_class
        self.receipt = self.router._outcome_metadata(self.request, started, outcome, self.plan, **extra)
        if outcome.error is not None:
            raise RouterError(outcome.error.error_class, outcome.error.safe_message)
        return outcome.result.data

    def stream(self, transforms: Tuple[Any, ...], open_stream: Any) -> Any:
        def first(model: Any, timeout: Optional[float]) -> Tuple[Any, Any]:
            # Only the first chunk is inside the retryable attempt.
            chunks = iter(open_stream(model, timeout))
            return chunks, next(chunks, _STREAM_END)

        chunks, chunk = self.run(transforms, first)
        failure: Optional[Tuple[str, str]] = None
        while chunk is not _STREAM_END:
            yield chunk
            try:
                chunk = next(chunks, _STREAM_END)
            except Exception as error:
                failure = _safe_exception(error)
                break
            if chunk is not _STREAM_END and time.monotonic() >= self.deadline:
                failure = ("provider_timeout", "The router invocation deadline was exhausted.")
                break
        if failure is None:
            return
        # Emitted chunks cannot be replayed, so a mid-stream failure is final.
        self.receipt["error_class"] = failure[0]
        self.receipt["fallback_attempts"].append({
            "provider": self.receipt.get("selected_provider"),
            "model": self.receipt.get("selected_model"),
            "error_class": failure[0],
            "latency_ms": 0,
            "retry": False,
        })
        raise RouterError(failure[0], failure[1])


def _vertex_runnable_proxy_class() -> Any:
    global _VERTEX_RUNNABLE_PROXY_CLASS
    if _VERTEX_RUNNABLE_PROXY_CLASS is not None:
        return _VERTEX_RUNNABLE_PROXY_CLASS

    # Keep LangChain optional for every non-chat router capability. This import is
    # reached only after policy has selected a Vertex chat factory.
    runnable_type = importlib.import_module("langchain_core.runnables").Runnable

    class VertexChatModelProxy(runnable_type):
        # With a governor, every real invocation runs through the router's route
        # loop. `_transforms` records structured-output/tool-binding views so each
        # refreshed model can be rebuilt with the same boundary.
        def __init__(self, model: Any, governor: Any = None, transforms: Tuple[Any, ...] = ()):
            self._model = model
            self._governor = governor
            self._transforms = transforms

        def _view(self, name: str, args: Tuple[Any, ...], kwargs: Dict[str, Any], view: Any) -> Any:
            return type(self)(view, self._governor, self._transforms + ((name, args, kwargs),))

        def _governed_call(self, method: str, input: Any, config: Any, kwargs: Dict[str, Any]) -> Any:
            def call(model: Any, timeout: Optional[float]) -> Any:
                call_kwargs = kwargs
                if timeout is not None:
                    # A shorter caller timeout stands; a longer one cannot expand
                    # the budget. The caller's kwargs are never mutated.
                    caller = kwargs.get("timeout")
                    if type(caller) in (int, float) and 0 < caller < timeout:
                        timeout = caller
                    call_kwargs = {**kwargs, "timeout": timeout}
                if config is None:
                    return getattr(model, method)(input, **call_kwargs)
                return getattr(model, method)(input, config=config, **call_kwargs)
            return call

        def get_inference_receipt(self) -> Optional[Dict[str, Any]]:
            governor = self.__dict__.get("_governor")
            if governor is None or governor.receipt is None:
                return None
            return copy.deepcopy(governor.receipt)

        def get_inference_deadline(self) -> Optional[float]:
            governor = self.__dict__.get("_governor")
            return governor.deadline if governor is not None else None

        @property
        def InputType(self) -> Any:
            return self._model.InputType

        @property
        def OutputType(self) -> Any:
            return self._model.OutputType

        @property
        def config_specs(self) -> Any:
            return self._model.config_specs

        def get_input_schema(self, config: Any = None) -> Any:
            return self._model.get_input_schema(config)

        def get_output_schema(self, config: Any = None) -> Any:
            return self._model.get_output_schema(config)

        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            if isinstance(schema, dict):
                schema = _vertex_response_schema(schema)
            view = self._model.with_structured_output(schema, **kwargs)
            if self._governor is None:
                return view
            return self._view("with_structured_output", (schema,), kwargs, view)

        def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
            if self._governor is not None:
                return self._governor.run(self._transforms, self._governed_call("invoke", input, config, kwargs))
            if config is None:
                return self._model.invoke(input, **kwargs)
            return self._model.invoke(input, config=config, **kwargs)

        # Governed async and batch calls use the Runnable defaults, which run the
        # governed sync invoke in an executor; the route loop stays the only path.
        async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
            if self._governor is not None:
                return await super().ainvoke(input, config, **kwargs)
            if config is None:
                return await self._model.ainvoke(input, **kwargs)
            return await self._model.ainvoke(input, config=config, **kwargs)

        def batch(
            self,
            inputs: List[Any],
            config: Any = None,
            *,
            return_exceptions: bool = False,
            **kwargs: Any,
        ) -> List[Any]:
            if self._governor is not None:
                return super().batch(inputs, config, return_exceptions=return_exceptions, **kwargs)
            return self._model.batch(
                inputs,
                config=config,
                return_exceptions=return_exceptions,
                **kwargs,
            )

        async def abatch(
            self,
            inputs: List[Any],
            config: Any = None,
            *,
            return_exceptions: bool = False,
            **kwargs: Any,
        ) -> List[Any]:
            if self._governor is not None:
                return await super().abatch(inputs, config, return_exceptions=return_exceptions, **kwargs)
            return await self._model.abatch(
                inputs,
                config=config,
                return_exceptions=return_exceptions,
                **kwargs,
            )

        def stream(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
            if self._governor is not None:
                yield from self._governor.stream(self._transforms, self._governed_call("stream", input, config, kwargs))
            elif config is None:
                yield from self._model.stream(input, **kwargs)
            else:
                yield from self._model.stream(input, config=config, **kwargs)

        async def astream(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
            if self._governor is not None:
                # Single governed result; nothing is emitted that a retry could replay.
                async for chunk in super().astream(input, config, **kwargs):
                    yield chunk
                return
            if config is None:
                stream = self._model.astream(input, **kwargs)
            else:
                stream = self._model.astream(input, config=config, **kwargs)
            async for chunk in stream:
                yield chunk

        def __call__(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
            return self.invoke(input, config=config, **kwargs)

        def __getattr__(self, name: str) -> Any:
            value = getattr(self._model, name)
            governor = self.__dict__.get("_governor")
            if governor is None:
                return value
            if name in _UNGOVERNED_MODEL_ATTRIBUTES or (name.startswith("_") and not name.startswith("__")):
                raise AttributeError("This model attribute is not available through the governed router factory.")
            if not callable(value):
                return value

            def governed(*args: Any, **kwargs: Any) -> Any:
                # Views such as bind_tools stay behind the boundary; plain values pass.
                view = value(*args, **kwargs)
                if callable(getattr(view, "invoke", None)):
                    return self._view(name, args, kwargs, view)
                return view
            return governed

    _VERTEX_RUNNABLE_PROXY_CLASS = VertexChatModelProxy
    return VertexChatModelProxy


def _vertex_chat_model(model: Any) -> Any:
    if callable(getattr(model, "with_structured_output", None)):
        return _vertex_runnable_proxy_class()(model)
    return model


class GoogleGenAIAdapter(ProviderAdapter):
    provider_id = "vertex_ai"
    capabilities = {"chat", "embedding", "search_answer", "image", "video", "tts", "voice", "music"}
    delegate_connector = "google-genai"

    def _credentials(self, route: Route) -> Any:
        return _vertex_service_account_credentials(route.credentials.get("credential"))

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_prompt", route, request)
        if delegated:
            if route.provider == "vertex_ai":
                delegated.data = _vertex_chat_model(delegated.data)
            return delegated
        try:
            if route.provider == "vertex_ai":
                module = importlib.import_module("langchain_google_vertexai")
                kwargs = {
                    "model_name": route.model,
                    "project": route.credentials.get("project"),
                    "location": route.credentials.get("location") or "global",
                    "request_parallelism": 1,
                    "timeout": route.timeout_ms / 1000.0,
                    # The router owns retries; SDK defaults would multiply its budget.
                    "max_retries": 0,
                }
                # gemini-3.8-flash gets no implicit sampling default; an explicit
                # value (including 0) is still forwarded.
                if route.model != "gemini-3.8-flash":
                    kwargs["temperature"] = request.options.get("temperature", 0.2)
                elif "temperature" in request.options:
                    kwargs["temperature"] = request.options["temperature"]
                if request.options.get("priority_paygo"):
                    kwargs["additional_headers"] = {
                        "x-vertex-ai-llm-shared-request-type": "priority"
                    }
                credentials = self._credentials(route)
                if credentials is not None:
                    kwargs["credentials"] = credentials
                model = module.ChatVertexAI(**{k: v for k, v in kwargs.items() if v is not None})
            else:
                module = importlib.import_module("langchain_google_genai")
                model = module.ChatGoogleGenerativeAI(
                    model=route.model,
                    google_api_key=route.credentials.get("api_key"),
                    temperature=request.options.get("temperature", 0.2),
                    timeout=route.timeout_ms / 1000.0,
                )
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)
        if route.provider == "vertex_ai":
            model = _vertex_chat_model(model)
        return AdapterResult(model)

    def create_embedding_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_embedding", route, request)
        if delegated:
            return delegated
        try:
            if route.provider == "vertex_ai":
                module = importlib.import_module("langchain_google_vertexai")
                kwargs = {
                    "model_name": route.model,
                    "project": route.credentials.get("project"),
                    "location": route.credentials.get("location") or "global",
                }
                credentials = self._credentials(route)
                if credentials is not None:
                    kwargs["credentials"] = credentials
                model = module.VertexAIEmbeddings(**{k: v for k, v in kwargs.items() if v is not None})
            else:
                module = importlib.import_module("langchain_google_genai")
                model = module.GoogleGenerativeAIEmbeddings(model=route.model, google_api_key=route.credentials.get("api_key"))
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)
        return AdapterResult(model)

    def invoke_search(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_search", route, request)
        if delegated:
            data = delegated.data
            if isinstance(data, Mapping) and "answer" in data:
                data = _chat_data(data["answer"], citations=data.get("search_results") if isinstance(data.get("search_results"), list) else [])
            elif not isinstance(data, Mapping) or "role" not in data:
                data = _chat_data(_content_from_response(data))
            delegated.data = data
            return delegated
        raise RouterError("provider_unavailable", "Google grounded search requires the existing runtime delegation service.")

    def invoke_image(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_image", route, request)
        if delegated:
            return delegated
        raise RouterError("provider_unavailable", "Google image generation requires the runtime delegation service.")

    def invoke_video(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_video", route, request)
        if delegated:
            return delegated
        raise RouterError("provider_unavailable", "Google video generation requires the runtime delegation service.")

    def invoke_tts(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_tts", route, request)
        if delegated:
            return delegated
        raise RouterError("provider_unavailable", "Google TTS requires the runtime delegation service.")

    def voice(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate(request.command, route, request)
        if delegated:
            return delegated
        raise RouterError("provider_unavailable", "Google custom voice operations require the runtime delegation service.")

    def invoke_music(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_music", route, request)
        if delegated:
            return delegated
        raise RouterError("provider_unavailable", "Google music generation requires the runtime delegation service.")


class VertexAnthropicAdapter(ProviderAdapter):
    """Anthropic Claude on Vertex AI Model Garden.

    Reuses the same Vertex service-account as the Gemini route (``vertex_ai``);
    Model Garden bills Claude under the GCP project, so no separate Anthropic
    credential is required.  Chat only — Claude on Vertex has no embedding,
    search-grounding, or media parity, so those capabilities fall through to the
    base ``unsupported_capability`` guard by design.
    """

    provider_id = "vertex_anthropic"
    capabilities = {"chat"}
    # Claude requires an explicit output cap and the langchain default is 1024,
    # which truncates long report/article generations.  Use a generous default
    # whenever the workflow does not set ``max_tokens`` (Entain workflows do not).
    default_max_tokens = 8192

    def _credentials(self, route: Route) -> Any:
        return _vertex_service_account_credentials(route.credentials.get("credential"))

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        try:
            module = importlib.import_module("langchain_google_vertexai.model_garden")
            kwargs = {
                "model_name": route.model,
                "project": route.credentials.get("project"),
                "location": route.credentials.get("location") or "global",
                "max_tokens": _safe_int(
                    request.options.get("max_tokens"),
                    self.default_max_tokens,
                    minimum=1,
                    maximum=64000,
                ),
            }
            # Claude 4.6+ (Sonnet 5, Opus 4.7/4.8, …) reject sampling params with
            # a 400 ("temperature is deprecated for this model"), so no default is
            # applied. The platform workflow prompt runner also injects
            # ``temperature: 0`` into every prompt task regardless of author
            # intent, so 0/None are treated as "unset" — only an explicit
            # non-zero temperature is forwarded on this route.
            if request.options.get("temperature"):
                kwargs["temperature"] = request.options["temperature"]
            credentials = self._credentials(route)
            if credentials is not None:
                kwargs["credentials"] = credentials
            model = module.ChatAnthropicVertex(**{k: v for k, v in kwargs.items() if v is not None})
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)
        return AdapterResult(model)


class OpenAICompatibleAdapter(ProviderAdapter):
    provider_id = "openai_compatible"
    capabilities = {"chat", "embedding", "transcription", "image", "search_answer"}

    def _chat_kwargs(self, route: Route, request: NormalizedRequest) -> Dict[str, Any]:
        kwargs = {
            "model": route.model,
            "api_key": route.credentials.get("api_key"),
            "temperature": request.options.get("temperature", 0.2),
            "timeout": route.timeout_ms / 1000.0,
            # The router owns retries; SDK defaults would multiply its budget.
            "max_retries": 0,
        }
        if route.endpoint:
            kwargs["base_url"] = route.endpoint
        if route.credentials.get("organization"):
            kwargs["organization"] = route.credentials["organization"]
        if route.credentials.get("project"):
            kwargs["default_headers"] = {"OpenAI-Project": route.credentials["project"]}
        if request.options.get("max_tokens") is not None:
            kwargs["max_tokens"] = request.options["max_tokens"]
        kwargs["extra_body"] = self._extra_body(route)
        return {key: value for key, value in kwargs.items() if value is not None}

    def _extra_body(self, route: Route) -> Optional[Dict[str, Any]]:
        return None

    def _response_extensions(self, response: Any) -> Dict[str, Any]:
        return {}

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        try:
            module = importlib.import_module("langchain_openai")
            return AdapterResult(module.ChatOpenAI(**self._chat_kwargs(route, request)))
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def create_embedding_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        try:
            module = importlib.import_module("langchain_openai")
            kwargs = self._chat_kwargs(route, request)
            kwargs.pop("temperature", None)
            kwargs.pop("max_tokens", None)
            return AdapterResult(module.OpenAIEmbeddings(**kwargs))
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def _client(self, route: Route) -> Any:
        try:
            module = importlib.import_module("openai")
            kwargs = {"api_key": route.credentials.get("api_key"), "timeout": route.timeout_ms / 1000.0, "max_retries": 0}
            if route.endpoint:
                kwargs["base_url"] = route.endpoint
            if route.credentials.get("organization"):
                kwargs["organization"] = route.credentials["organization"]
            return module.OpenAI(**{k: v for k, v in kwargs.items() if v is not None})
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def invoke_chat(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        messages = request.input.get("messages")
        if not messages:
            prompt = request.input.get("prompt") or request.input.get("input")
            if prompt in (None, ""):
                raise RouterError("invalid_request", "Chat execution requires messages or a prompt.")
            messages = [{"role": "user", "content": prompt}]
        kwargs = {"model": route.model, "messages": messages, "stream": False}
        for key in ("temperature", "max_tokens", "response_format", "tools"):
            if request.options.get(key) is not None:
                kwargs[key] = request.options[key]
        extra_body = self._extra_body(route)
        if extra_body is not None:
            kwargs["extra_body"] = extra_body
        try:
            response = self._client(route).chat.completions.create(**kwargs)
            choice = response.choices[0]
            message = choice.message
            content = getattr(message, "content", None)
            tool_calls = getattr(message, "tool_calls", None) or []
            usage = getattr(response, "usage", None)
            if usage is not None and hasattr(usage, "model_dump"):
                usage = usage.model_dump()
            return AdapterResult(
                _chat_data(content, finish_reason=getattr(choice, "finish_reason", None), tool_calls=tool_calls),
                provider_request_id=getattr(response, "id", None),
                usage=usage,
                extensions=self._response_extensions(response),
            )
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def invoke_image(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        prompt = request.input.get("prompt") or request.input.get("input")
        if not prompt:
            raise RouterError("invalid_request", "Image generation requires a prompt.")
        if request.options.get("operation") == "edit":
            raise RouterError("unsupported_capability", "Image editing is not enabled for this OpenAI-compatible route.")
        try:
            kwargs = {"model": route.model, "prompt": prompt, "response_format": "b64_json"}
            for key in ("size", "quality", "style"):
                if request.options.get(key) is not None:
                    kwargs[key] = request.options[key]
            response = self._client(route).images.generate(**kwargs)
            item = response.data[0]
            encoded = getattr(item, "b64_json", None)
            if not encoded:
                raise RouterError("provider_bad_response", "The image provider returned no inline artifact.", transient=True)
            content = base64.b64decode(encoded)
            output = self.media.output_path(request.output.get("path"), ".png", "openai-image")
            output.write_bytes(content)
            return AdapterResult(
                {"path": output.name, "bytes": len(content), "media_type": "image/png"},
                provider_request_id=getattr(response, "id", None),
            )
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def transcribe(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        path = self.media.local_input(request.input.get("audio_path"), "audio/")
        try:
            with path.open("rb") as audio:
                response = self._client(route).audio.transcriptions.create(model=route.model, file=audio)
            return AdapterResult({"text": _content_from_response(response), "segments": getattr(response, "segments", None)})
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)


class AzureFoundryAdapter(OpenAICompatibleAdapter):
    provider_id = "azure_foundry"
    capabilities = {"chat", "embedding"}

    def _azure_kwargs(self, route: Route, request: NormalizedRequest) -> Dict[str, Any]:
        return {
            "api_key": route.credentials.get("api_key"),
            "azure_endpoint": route.endpoint,
            "api_version": route.credentials.get("api_version"),
            "azure_deployment": route.credentials.get("deployment") or route.model,
            "timeout": route.timeout_ms / 1000.0,
            "temperature": request.options.get("temperature", 0.2),
        }

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        try:
            module = importlib.import_module("langchain_openai")
            return AdapterResult(module.AzureChatOpenAI(**{k: v for k, v in self._azure_kwargs(route, request).items() if v is not None}))
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def create_embedding_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        try:
            module = importlib.import_module("langchain_openai")
            kwargs = self._azure_kwargs(route, request)
            kwargs.pop("temperature", None)
            return AdapterResult(module.AzureOpenAIEmbeddings(**{k: v for k, v in kwargs.items() if v is not None}))
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def _client(self, route: Route) -> Any:
        try:
            module = importlib.import_module("openai")
            return module.AzureOpenAI(
                api_key=route.credentials.get("api_key"),
                azure_endpoint=route.endpoint,
                api_version=route.credentials.get("api_version"),
                timeout=route.timeout_ms / 1000.0,
            )
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def invoke_chat(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        original = route.model
        route.model = route.credentials.get("deployment") or route.model
        try:
            return super().invoke_chat(route, request)
        finally:
            route.model = original


class GroqAdapter(ProviderAdapter):
    provider_id = "groq"
    capabilities = {"chat"}
    delegate_connector = "groq"

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_prompt", route, request)
        if delegated:
            return delegated
        try:
            module = importlib.import_module("langchain_groq")
            kwargs = {
                "api_key": route.credentials.get("api_key"),
                "model_name": route.model,
                "temperature": request.options.get("temperature", 0.2),
                "timeout": route.timeout_ms / 1000.0,
            }
            return AdapterResult(module.ChatGroq(**{k: v for k, v in kwargs.items() if v is not None}))
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)


class CerebrasAdapter(OpenAICompatibleAdapter):
    provider_id = "cerebras"
    capabilities = {"chat"}
    delegate_connector = "cerebras"

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_prompt", route, request)
        if delegated is not None:
            return delegated
        return super().create_chat_model(route, request)

    def invoke_chat(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        command = "completion_receipt" if request.command == "completion_receipt" else "invoke_chat"
        delegated = self._delegate(command, route, request)
        if delegated is not None:
            data = delegated.data
            if isinstance(data, Mapping) and "role" in data:
                return delegated
            if isinstance(data, Mapping) and "output" in data:
                delegated.data = _chat_data(data.get("output"), extensions={"completion_receipt": dict(data)})
            else:
                delegated.data = _chat_data(_content_from_response(data))
            return delegated
        return super().invoke_chat(route, request)


def _sonar_url(value: Any) -> Optional[str]:
    """Return a provider-supplied URL only if it is a plain http(s) web address."""
    if not isinstance(value, str) or not value or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None
    try:
        parsed = urlparse(value)
        parsed.port  # raises ValueError for a malformed or out-of-range port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or "@" in parsed.netloc:
        return None
    return value


def _sonar_citations(body: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Normalize web citations, preserving original marker indices when supplied.

    Invalid/attachment entries are dropped. Consumers matching answer markers
    must use citation_index, not the filtered list position. Titles come only
    from a web search result with the exact same URL.
    """
    titles: Dict[str, str] = {}
    web: List[str] = []
    attachments = set()
    for item in body.get("search_results") or []:
        if not isinstance(item, Mapping):
            continue
        url = _sonar_url(item.get("url"))
        if not url:
            continue
        if item.get("source", "web") == "attachment":
            attachments.add(url)
            continue
        web.append(url)
        title = item.get("title")
        titles.setdefault(url, title if isinstance(title, str) else "")
    citations = body.get("citations")
    urls = citations if isinstance(citations, list) else web
    normalized = []
    for index, raw in enumerate(urls, 1):
        url = _sonar_url(raw)
        if not url or (url in attachments and url not in titles):
            continue
        item: Dict[str, Any] = {"url": url, "title": titles.get(url, "")}
        if isinstance(citations, list):
            item["citation_index"] = index
        normalized.append(item)
    return normalized


def _search_answer_text(body: Any) -> Tuple[str, Any]:
    """Return (content, finish_reason) of a chat-completions-shaped search answer.

    Refusals fail provider_content_rejected without echoing provider text; an
    empty, missing, non-text or truncated answer fails provider_bad_response.
    Nothing without an answer is ever returned as a success.
    """
    if not isinstance(body, Mapping):
        raise RouterError("provider_bad_response", "The search provider returned no usable answer.")
    choices = body.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], Mapping) else {}
    message = _as_dict(choice.get("message"))
    content = message.get("content")
    finish_reason = choice.get("finish_reason")
    if finish_reason == "content_filter" or message.get("refusal"):
        raise RouterError("provider_content_rejected", "The provider declined to answer this request.")
    if not isinstance(content, str) or not content.strip() or finish_reason not in (None, "stop"):
        raise RouterError("provider_bad_response", "The search provider returned no usable answer.")
    return content, finish_reason


def _gateway_native_prompt(messages: Any) -> List[Dict[str, Any]]:
    """Chat messages -> the gateway's AI SDK (LanguageModelV3) prompt.

    Only plain-text system/user/assistant turns are accepted; anything else
    (tool turns, multimodal parts, non-text content) is refused instead of being
    silently reshaped.
    """
    prompt: List[Dict[str, Any]] = []
    for message in messages if isinstance(messages, list) else []:
        role = message.get("role") if isinstance(message, Mapping) else None
        content = message.get("content") if isinstance(message, Mapping) else None
        if role not in ("system", "user", "assistant") or not isinstance(content, str):
            raise RouterError("invalid_request", "Gateway search accepts only plain-text system, user and assistant messages.")
        if role == "system":
            prompt.append({"role": "system", "content": content})
        else:
            prompt.append({"role": role, "content": [{"type": "text", "text": content}]})
    if not prompt:
        raise RouterError("invalid_request", "Search execution requires messages or a prompt.")
    return prompt


def _gateway_native_answer(body: Any) -> Tuple[str, str]:
    """Return (content, "stop") from a gateway AI SDK generate result.

    The answer is the concatenated `text` parts. A content-filter finish fails
    provider_content_rejected without echoing provider text; an empty answer or
    any other finish (length, error, tool calls) fails provider_bad_response.
    """
    if not isinstance(body, Mapping) or not isinstance(body.get("content"), list):
        raise RouterError("provider_bad_response", "The search provider returned no usable answer.")
    finish = body.get("finishReason")
    unified = finish.get("unified") if isinstance(finish, Mapping) else finish
    if unified == "content-filter":
        raise RouterError("provider_content_rejected", "The provider declined to answer this request.")
    texts = [part.get("text") for part in body["content"] if isinstance(part, Mapping) and part.get("type") == "text"]
    if unified != "stop" or not texts or not all(isinstance(text, str) for text in texts):
        raise RouterError("provider_bad_response", "The search provider returned no usable answer.")
    content = "".join(texts)
    if not content.strip():
        raise RouterError("provider_bad_response", "The search provider returned no usable answer.")
    return content, "stop"


def _gateway_native_citations(body: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """URL `source` parts of a gateway AI SDK result, in order.

    Perplexity numbers its sources; that id is the answer's [n] marker and is
    kept as citation_index only when it is a positive integer. Invalid URLs are
    dropped. Sources are never derived from answer text.
    """
    normalized: List[Dict[str, Any]] = []
    for part in body.get("content") or []:
        if not isinstance(part, Mapping) or part.get("type") != "source" or part.get("sourceType") != "url":
            continue
        url = _sonar_url(part.get("url"))
        if not url:
            continue
        title = part.get("title")
        item: Dict[str, Any] = {"url": url, "title": title if isinstance(title, str) else ""}
        marker = part.get("id")
        if isinstance(marker, str) and marker.isdigit() and marker.isascii():
            marker = int(marker)
        if type(marker) is int and marker > 0:
            item["citation_index"] = marker
        normalized.append(item)
    return normalized


def _gateway_native_usage(body: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Token usage in the router's prompt/completion/total shape, if reported."""
    usage = body.get("usage")
    if not isinstance(usage, Mapping):
        return None

    def total(value: Any) -> Optional[int]:
        value = value.get("total") if isinstance(value, Mapping) else value
        return value if type(value) is int else None

    prompt, completion = total(usage.get("inputTokens")), total(usage.get("outputTokens"))
    if prompt is None and completion is None:
        return None
    out: Dict[str, Any] = {"prompt_tokens": prompt, "completion_tokens": completion}
    out["total_tokens"] = (prompt or 0) + (completion or 0)
    calls = _as_dict(_as_dict(body.get("providerMetadata")).get("gateway")).get("billableWebSearchCalls")
    if type(calls) is int:
        out["web_search_calls"] = calls
    return out


def _gateway_native_receipt(body: Mapping[str, Any]) -> Dict[str, Any]:
    """Request id and the upstream provider/model the gateway reports, if any."""
    gateway = _as_dict(_as_dict(body.get("providerMetadata")).get("gateway"))
    routing = _as_dict(gateway.get("routing"))
    response = _as_dict(body.get("response"))
    found: Dict[str, Any] = {}
    for key, value in (
        ("provider_request_id", gateway.get("generationId") or response.get("id")),
        ("upstream_provider", routing.get("finalProvider")),
        ("upstream_model", response.get("modelId") or routing.get("canonicalSlug")),
    ):
        if isinstance(value, str) and value:
            found[key] = value
    return found


class PerplexityAdapter(OpenAICompatibleAdapter):
    """Perplexity Sonar search over the documented POST /v1/sonar contract.

    Reuses the inherited OpenAI SDK client (router-owned timeout, max_retries=0)
    only as an HTTP transport. Chat is inherited unchanged and not enabled.
    """

    provider_id = "perplexity"
    capabilities = {"chat", "search_answer"}

    def invoke_search(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        messages = request.input.get("messages")
        if not messages:
            prompt = request.input.get("prompt") or request.input.get("input")
            if not prompt:
                raise RouterError("invalid_request", "Search execution requires messages or a prompt.")
            messages = [{"role": "user", "content": prompt}]
        # Fixed fields only: web search always on, no classifier deciding to skip it.
        payload = {
            "model": route.model,
            "messages": messages,
            "stream": False,
            "disable_search": False,
            "enable_search_classifier": False,
        }
        try:
            body = self._client(route).post("/v1/sonar", cast_to=Dict[str, Any], body=payload)
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)
        content, finish_reason = _search_answer_text(body)
        usage = body.get("usage")
        model = body.get("model")
        return AdapterResult(
            _chat_data(
                content,
                finish_reason=finish_reason,
                citations=_sonar_citations(body),
                extensions={"provider_model": model} if isinstance(model, str) and model else None,
            ),
            provider_request_id=body.get("id") if isinstance(body.get("id"), str) else None,
            usage=dict(usage) if isinstance(usage, Mapping) else None,
        )


class XAIAdapter(OpenAICompatibleAdapter):
    provider_id = "xai"
    capabilities = {"chat", "search_answer"}

    def invoke_search(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        prompt = request.input.get("prompt") or request.input.get("input")
        if prompt in (None, ""):
            messages = request.input.get("messages") or []
            prompt = "\n".join(str(item.get("content", "")) for item in messages if isinstance(item, Mapping))
        if not prompt:
            raise RouterError("invalid_request", "Search execution requires a prompt or messages.")
        tools = request.options.get("tools") or [{"type": "web_search"}]
        try:
            response = self._client(route).responses.create(model=route.model, input=prompt, tools=tools)
            content = getattr(response, "output_text", None) or _content_from_response(response)
            citations = []
            for output in getattr(response, "output", None) or []:
                for item in getattr(output, "content", None) or []:
                    for annotation in getattr(item, "annotations", None) or []:
                        if hasattr(annotation, "model_dump"):
                            citations.append(annotation.model_dump())
            usage = getattr(response, "usage", None)
            if usage is not None and hasattr(usage, "model_dump"):
                usage = usage.model_dump()
            return AdapterResult(
                _chat_data(content, citations=citations, extensions={"tools": tools}),
                provider_request_id=getattr(response, "id", None),
                usage=usage,
            )
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)


class VercelGatewayAdapter(OpenAICompatibleAdapter):
    """Vercel AI Gateway over its OpenAI-compatible endpoint.

    The only provider-specific mapping is retention: with operator opt-in every
    request, on both the direct and the returned-model path, carries the
    gateway ZDR flag; otherwise the field is omitted, never sent as false.
    """

    provider_id = "vercel_gateway"
    capabilities = {"chat", "search_answer"}

    def _extra_body(self, route: Route) -> Optional[Dict[str, Any]]:
        if _as_bool(route.config.get("zero_data_retention")):
            return copy.deepcopy(GATEWAY_ZDR_BODY)
        return None

    def _response_extensions(self, response: Any) -> Dict[str, Any]:
        model = getattr(response, "model", None)
        return {"upstream_model": model} if isinstance(model, str) and model else {}

    def invoke_search(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        """Grounded web search through the gateway's AI SDK language-model endpoint.

        The gateway's OpenAI-compatible endpoints (chat completions and
        responses) answer Perplexity requests but drop the search sources; only
        the AI SDK protocol returns them, as `source` content parts. This sends
        the same request @ai-sdk/gateway sends (protocol 0.0.1, spec v3,
        non-streaming) to POST {gateway origin}/v3/ai/language-model.

        Only grounded model families are accepted. The body is fixed: the prompt,
        optional caller temperature/max_tokens, and the operator-owned
        providerOptions. `only` pins the upstream provider so the gateway cannot
        fail over to a provider the operator did not choose, and no `models` list
        is sent, so there is no gateway-side model fallback.
        """
        model = str(route.model or "")
        if not model.startswith(GATEWAY_SEARCH_MODEL_PREFIXES):
            raise RouterError("unsupported_capability", "This gateway model does not provide grounded web search.")
        sources = (request.options, request.raw, _as_dict(request.raw.get("params")))
        for name in GATEWAY_SEARCH_UNSUPPORTED_OPTIONS:
            if any(source.get(name) not in (None, "") for source in sources):
                raise RouterError("unsupported_option", f"The gateway search route does not support '{name}'.")
        messages = request.input.get("messages")
        if not messages:
            prompt = request.input.get("prompt") or request.input.get("input")
            if not prompt:
                raise RouterError("invalid_request", "Search execution requires messages or a prompt.")
            messages = [{"role": "user", "content": prompt}]
        gateway_options: Dict[str, Any] = {"only": [model.split("/", 1)[0]]}
        if _as_bool(route.config.get("zero_data_retention")):
            gateway_options.update(GATEWAY_ZDR_BODY["providerOptions"]["gateway"])
        payload: Dict[str, Any] = {
            "prompt": _gateway_native_prompt(messages),
            "providerOptions": {"gateway": gateway_options},
        }
        if request.options.get("temperature") is not None:
            payload["temperature"] = request.options["temperature"]
        if request.options.get("max_tokens") is not None:
            payload["maxOutputTokens"] = request.options["max_tokens"]
        endpoint = urlparse(route.endpoint or FIXED_PROVIDER_ENDPOINTS["vercel_gateway"])
        url = f"{endpoint.scheme}://{endpoint.netloc}{GATEWAY_LANGUAGE_MODEL_PATH}"
        headers = {**GATEWAY_LANGUAGE_MODEL_HEADERS, "ai-language-model-id": model}
        try:
            body = self._client(route).post(url, cast_to=Dict[str, Any], body=payload, options={"headers": headers})
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)
        content, finish_reason = _gateway_native_answer(body)
        citations = _gateway_native_citations(body)
        found = _gateway_native_receipt(body)
        extensions = {key: found[key] for key in ("upstream_model", "upstream_provider") if key in found}
        return AdapterResult(
            _chat_data(
                content,
                finish_reason=finish_reason,
                citations=citations,
                extensions={"citation_source": "source_parts" if citations else "none"},
            ),
            provider_request_id=found.get("provider_request_id"),
            usage=_gateway_native_usage(body),
            extensions=extensions,
        )


class NvidiaNimAdapter(OpenAICompatibleAdapter):
    provider_id = "nvidia_nim"
    capabilities = {"chat"}
    delegate_connector = "nvidia-nim"

    def create_chat_model(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        # Preserve the provider connector contract: legacy nvidia-nim invoke_chat is a factory.
        delegated = self._delegate("invoke_chat", route, request)
        if delegated is not None:
            return delegated
        return super().create_chat_model(route, request)

    def invoke_chat(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("completion_receipt", route, request)
        if delegated is not None:
            data = delegated.data
            if isinstance(data, Mapping) and "output" in data:
                delegated.data = _chat_data(data.get("output"), extensions={"completion_receipt": dict(data)})
            return delegated
        return super().invoke_chat(route, request)


class StabilityAdapter(ProviderAdapter):
    provider_id = "stability"
    capabilities = {"image"}
    delegate_connector = "stability"

    def invoke_image(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("generate_image", route, request)
        if delegated:
            return delegated
        prompt = request.input.get("prompt") or request.input.get("input")
        if not prompt:
            raise RouterError("invalid_request", "Image generation requires a prompt.")
        try:
            requests = importlib.import_module("requests")
            endpoint = f"{route.endpoint.rstrip('/')}/v2beta/stable-image/generate/core"
            response = requests.post(
                endpoint,
                headers={"Authorization": f"Bearer {route.credentials.get('api_key')}", "Accept": "image/*"},
                files={"none": (None, "")},
                data={"prompt": prompt, "output_format": request.options.get("output_format", "png")},
                timeout=route.timeout_ms / 1000.0,
                allow_redirects=False,
            )
            response.raise_for_status()
            suffix = "." + str(request.options.get("output_format") or "png").lstrip(".")
            output = self.media.output_path(request.output.get("path"), suffix, "stability-image")
            output.write_bytes(response.content)
            return AdapterResult({"path": output.name, "bytes": len(response.content), "media_type": response.headers.get("content-type")})
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)


class ElevenLabsAdapter(ProviderAdapter):
    provider_id = "elevenlabs"
    capabilities = {"tts", "voice"}
    delegate_connector = "elevenlabs"

    def invoke_tts(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("get_text_to_speech", route, request)
        if delegated:
            return delegated
        text = request.input.get("text") or request.input.get("prompt") or request.input.get("input")
        voice_id = request.options.get("voice_id") or request.options.get("voice")
        if not text or not voice_id:
            raise RouterError("invalid_request", "Text and voice_id are required for text to speech.")
        try:
            requests = importlib.import_module("requests")
            response = requests.post(
                f"{route.endpoint.rstrip('/')}/text-to-speech/{voice_id}",
                headers={"xi-api-key": route.credentials.get("api_key"), "content-type": "application/json"},
                json={"text": text, "model_id": route.model},
                timeout=route.timeout_ms / 1000.0,
                allow_redirects=False,
            )
            response.raise_for_status()
            output = self.media.output_path(request.output.get("path"), ".mp3", "elevenlabs-tts")
            output.write_bytes(response.content)
            return AdapterResult({"path": output.name, "bytes": len(response.content), "media_type": "audio/mpeg"})
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)

    def voice(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        command = "get_voices" if request.command in {"list_voices", "get_voices"} else request.command
        delegated = self._delegate(command, route, request)
        if delegated:
            return delegated
        raise RouterError("provider_unavailable", "Voice management requires the runtime delegation service.")


class GoogleSpeechAdapter(ProviderAdapter):
    provider_id = "google_speech"
    capabilities = {"transcription"}
    delegate_connector = "google-speech-to-text"

    def transcribe(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        delegated = self._delegate("invoke_transcribe", route, request)
        if delegated:
            return delegated
        path = self.media.local_input(request.input.get("audio_path"), "audio/")
        try:
            speech = importlib.import_module("google.cloud.speech")
            client_kwargs: Dict[str, Any] = {}
            credential = route.credentials.get("credential")
            if credential:
                info = json.loads(credential) if isinstance(credential, str) else credential
                client_kwargs["credentials"] = _google_credentials(
                    info, ["https://www.googleapis.com/auth/cloud-platform"]
                )
            client = speech.SpeechClient(**client_kwargs)
            audio = speech.RecognitionAudio(content=path.read_bytes())
            config = speech.RecognitionConfig(
                language_code=request.options.get("language_code") or request.options.get("language") or "en-US",
                model=route.model or "latest_long",
            )
            response = client.recognize(config=config, audio=audio)
            text = " ".join(result.alternatives[0].transcript for result in response.results if result.alternatives)
            return AdapterResult({"text": text, "segments": []})
        except RouterError:
            raise
        except Exception as error:
            error_class, message = _safe_exception(error)
            raise RouterError(error_class, message)


class BytePlusAdapter(ProviderAdapter):
    provider_id = "byteplus_modelark"
    capabilities = {"video"}
    delegate_connector = "byteplus-modelark"

    COMMAND_BY_OPERATION = {
        "create_task": "post-contents/generations/tasks",
        "get_task": "get-contents/generations/tasks/{id}",
        "list_tasks": "get-contents/generations/tasks",
        "delete_task": "delete-contents/generations/tasks/{id}",
        "wait_for_task": "get-contents/generations/tasks/{id}",
    }

    def invoke_video(self, route: Route, request: NormalizedRequest) -> AdapterResult:
        operation = str(request.options.get("operation") or "create_task")
        if operation not in self.COMMAND_BY_OPERATION:
            raise RouterError("invalid_request", "The requested video task operation is not supported.")
        command = self.COMMAND_BY_OPERATION[operation]
        delegated = self._delegate(command, route, request)
        if delegated:
            if not isinstance(delegated.data, Mapping):
                # list_tasks returns a list; preserve non-mapping payloads verbatim.
                return delegated
            data = dict(delegated.data)
            state = str(data.get("state") or data.get("status") or "queued").lower()
            state_map = {"pending": "queued", "processing": "running", "success": "succeeded", "completed": "succeeded", "error": "failed", "deleted": "cancelled"}
            data["state"] = state_map.get(state, state if state in {"queued", "running", "succeeded", "failed", "cancelled", "expired"} else "queued")
            data.setdefault("task_id", data.get("id"))
            data.setdefault("poll_after_ms", 5000)
            data.setdefault("result", None)
            delegated.data = data
            return delegated
        raise RouterError("provider_unavailable", "BytePlus video operations require the runtime delegation service.")


class AdapterRegistry:
    def __init__(self, runtime: RuntimeFacade, media: MediaSecurity):
        self.runtime = runtime
        self.media = media
        self.factories = {
            "google_genai": GoogleGenAIAdapter,
            "vertex_anthropic": VertexAnthropicAdapter,
            "openai_compatible": OpenAICompatibleAdapter,
            "azure_foundry": AzureFoundryAdapter,
            "groq": GroqAdapter,
            "cerebras": CerebrasAdapter,
            "perplexity": PerplexityAdapter,
            "xai": XAIAdapter,
            "nvidia_nim": NvidiaNimAdapter,
            "vercel_gateway": VercelGatewayAdapter,
            "stability": StabilityAdapter,
            "elevenlabs": ElevenLabsAdapter,
            "google_speech": GoogleSpeechAdapter,
            "byteplus_modelark": BytePlusAdapter,
        }

    def get(self, route: Route) -> ProviderAdapter:
        injected = self.runtime.adapter(route.provider)
        if injected is not None:
            return injected
        factory = self.factories.get(route.adapter)
        if factory is None:
            raise RouterError("unsupported_capability", "The selected provider adapter is not installed.")
        adapter = factory(self.runtime, self.media)
        if route.capability != "management" and route.capability not in adapter.capabilities:
            raise RouterError("unsupported_capability", "The selected provider does not support this capability.")
        return adapter


class Router:
    def __init__(self, runtime_candidate: Any = None):
        self.runtime = RuntimeFacade(runtime_candidate)
        self.config = _deep_merge(DEFAULT_CONFIG, self.runtime.config())
        self.normalizer = RequestNormalizer(self.config, self.runtime)
        self.policy = PolicyEngine(self.config, self.runtime)
        self.media = MediaSecurity(self.config)
        self.registry = AdapterRegistry(self.runtime, self.media)

    @staticmethod
    def _decision_method(route_reason: Any, fallback_used: bool, capability: Optional[str]) -> str:
        """Return a stable, UI-friendly decision class.

        ``route_reason`` intentionally keeps its detailed policy value (for
        example ``remap:profile:fast``). Consumers should not have to parse
        that free-form detail to group decisions, though. This mirrors the
        explicit router contract proven by the SportingBOT chat gateway.
        """
        if capability == "management":
            return "management"
        if fallback_used:
            return "fallback"
        reason = str(route_reason or "")
        if reason == "explicit_provider":
            return "explicit_override"
        if reason.startswith("remap:capability:"):
            return "capability_remap"
        if reason.startswith("remap:family:"):
            return "family_remap"
        if reason.startswith("remap:profile:"):
            return "profile_remap"
        if reason.startswith("profile:"):
            return "profile"
        if reason.startswith("default:"):
            return "capability_default"
        return "unresolved"

    def _metadata(self, request: Optional[NormalizedRequest], started: float, **updates: Any) -> Dict[str, Any]:
        metadata = {
            "contract_version": CONTRACT_VERSION,
            "capability": request.capability if request else None,
            "operation_mode": request.operation_mode if request else None,
            "requested_profile": request.profile if request else None,
            "selected_provider": None,
            "selected_model": None,
            "resolved_route": None,
            "decision_method": "unresolved",
            "route_reason": None,
            "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
            "fallback_used": False,
            "fallback_attempts": [],
            "provider_request_id": None,
            "usage": None,
            "error_class": None,
        }
        if request and request.conflicts:
            metadata["normalization_conflicts"] = list(request.conflicts)
        if request and "priority_paygo" in request.options:
            metadata["requested_priority_paygo"] = request.options["priority_paygo"]
        upstream_model = updates.pop("upstream_model", None)
        upstream_provider = updates.pop("upstream_provider", None)
        metadata.update(updates)
        if request and request.operation_mode == "factory" and metadata.get("execution_phase") != "inference":
            # A factory receipt is written when the model object is built, before
            # any inference happens: the elapsed time is construction, and there
            # is no usage to report. Name it for what it is so a consumer cannot
            # present it as inference latency. A governed inference receipt
            # (execution_phase="inference") does time real calls and keeps them.
            metadata["construction_latency_ms"] = metadata.pop("latency_ms")
            metadata.pop("usage", None)
            metadata["fallback_attempts"] = [
                {("construction_latency_ms" if key == "latency_ms" else key): value for key, value in attempt.items()}
                for attempt in metadata.get("fallback_attempts") or []
            ]
        selected_provider = metadata.get("selected_provider")
        provider_conf = _as_dict(_as_dict(self.config.get("providers")).get(selected_provider))
        if provider_conf.get("adapter") == "vercel_gateway":
            metadata.update(_gateway_receipt(provider_conf, upstream_model, upstream_provider))
        if selected_provider:
            metadata["resolved_route"] = {
                "provider": selected_provider,
                "model": metadata.get("selected_model"),
                "capability": request.capability if request else None,
                "operation_mode": request.operation_mode if request else None,
            }
        metadata["decision_method"] = self._decision_method(
            metadata.get("route_reason"),
            bool(metadata.get("fallback_used")),
            request.capability if request else None,
        )
        return metadata

    def _success(self, data: Any, message: str, metadata: Mapping[str, Any]) -> Dict[str, Any]:
        return {"status": True, "data": data, "message": message, "metadata": dict(metadata)}

    def _failure(self, error: RouterError, metadata: Mapping[str, Any]) -> Dict[str, Any]:
        result = {
            "status": False,
            "data": None,
            "message": error.safe_message,
            "metadata": {**dict(metadata), "error_class": error.error_class},
            "error": error.safe_message,
        }
        return result

    def _management(self, request: NormalizedRequest, started: float) -> Dict[str, Any]:
        providers = _as_dict(self.config.get("providers"))
        explicit = request.provider
        entries: List[Dict[str, Any]] = []
        for provider, conf_value in providers.items():
            provider = _canonical_provider(provider) or provider
            if explicit and provider != explicit:
                continue
            conf = _as_dict(conf_value)
            enabled = _as_bool(conf.get("enabled")) or (provider == "nvidia_nim" and bool(os.getenv("NVIDIA_NIM_CHAT_BASE_URL")))
            allowed_models = _as_dict(conf.get("allowed_models"))
            if request.command == "list_models":
                if not enabled:
                    continue
                for capability, models in allowed_models.items():
                    for model in models or []:
                        entries.append({"provider": provider, "model": model, "capability": capability, "enabled": True})
                env_name = conf.get("allowed_models_env")
                if env_name and os.getenv(str(env_name)):
                    for model in [item.strip() for item in os.getenv(str(env_name), "").split(",") if item.strip()]:
                        entries.append({"provider": provider, "model": model, "capability": "chat", "enabled": True})
            else:
                missing: List[str] = []
                credential_names = [conf.get("credential_env"), *(conf.get("credential_env_aliases") or [])]
                has_credential = conf.get("credential") or any(
                    name and os.getenv(str(name)) for name in credential_names
                )
                if enabled and conf.get("credential_env") and not has_credential:
                    missing.append("credential")
                if enabled and conf.get("endpoint_env") and not (conf.get("endpoint") or os.getenv(str(conf.get("endpoint_env")))):
                    missing.append("endpoint")
                entry = {
                    "provider": provider,
                    "enabled": enabled,
                    "ready": enabled and not missing,
                    "missing": missing,
                    "adapter": conf.get("adapter"),
                    "capabilities": sorted(key for key, models in allowed_models.items() if models),
                    "models": {key: list(models) for key, models in allowed_models.items() if models},
                }
                if conf.get("adapter") == "vercel_gateway":
                    receipt = _gateway_receipt(conf)
                    entry["zdr_mode"] = receipt["zdr_mode"]
                    entry["gateway"] = {
                        "backend": receipt["gateway"]["backend"],
                        "zdr_effective": "unknown",
                        "zdr_entitlement": "unknown",
                        "account_byok": "unknown",
                    }
                entries.append(entry)
        message = "Allowed models listed." if request.command == "list_models" else "Router health evaluated."
        extra: Dict[str, Any] = {}
        if request.command == "list_models":
            # The intent map travels in metadata, not in data: `data` is a list
            # of models and a caller iterating it should not have to guard
            # against entries of a second shape. A caller picking a profile can
            # still read what each one is for without going to the source,
            # which is how "fast" ends up used for a job that needed "quality".
            intents = _as_dict(self.config.get("profile_intents"))
            profiles = _as_dict(self.config.get("profiles"))
            # Only profiles that actually route are advertised. "multimodal"
            # ships as an empty placeholder for per-environment override, and
            # publishing it as a usable intent would be a promise the router
            # cannot keep.
            published = []
            for name, description in intents.items():
                capabilities = sorted(_as_dict(profiles.get(name)).keys())
                if not capabilities:
                    continue
                published.append({"profile": name, "intent": description, "capabilities": capabilities})
            extra["profiles"] = published
        return self._success(entries, message, self._metadata(request, started, **extra))

    def _execute_adapter(self, adapter: ProviderAdapter, route: Route, request: NormalizedRequest) -> AdapterResult:
        if request.capability == "chat":
            if request.operation_mode == "factory":
                return adapter.create_chat_model(route, request)
            return adapter.invoke_chat(route, request)
        if request.capability == "embedding":
            if request.operation_mode == "factory":
                return adapter.create_embedding_model(route, request)
            return adapter.embed(route, request)
        if request.capability == "search_answer":
            return adapter.invoke_search(route, request)
        if request.capability == "image":
            return adapter.invoke_image(route, request)
        if request.capability == "video":
            return self._video(adapter, route, request)
        if request.capability == "transcription":
            return adapter.transcribe(route, request)
        if request.capability == "tts":
            return adapter.invoke_tts(route, request)
        if request.capability == "voice":
            return adapter.voice(route, request)
        if request.capability == "music":
            return adapter.invoke_music(route, request)
        raise RouterError("unsupported_capability", "The requested capability is not supported.")

    def _video(self, adapter: ProviderAdapter, route: Route, request: NormalizedRequest) -> AdapterResult:
        operation = str(request.options.get("operation") or "create_task")
        scope = self.runtime.scope()
        task_id = request.options.get("task_id") or request.input.get("task_id")
        if operation != "create_task":
            authorization = self.runtime.task_call("authorize", {"operation": operation, "task_id": task_id, "scope": scope, "provider": route.provider})
            if authorization is None:
                raise RouterError("policy_provider_not_allowed", "Async task administration requires the runtime task service.")
            if authorization is False or (isinstance(authorization, Mapping) and authorization.get("authorized") is False):
                raise RouterError("policy_provider_not_allowed", "The async task is not authorized for this caller.")
        result = adapter.invoke_video(route, request)
        if operation == "create_task" and isinstance(result.data, Mapping):
            receipt = {
                "task_id": result.data.get("task_id") or result.data.get("id"),
                "provider": route.provider,
                "model": route.model,
                "scope": scope,
                "creator": scope.get("actor_id"),
            }
            stored = self.runtime.task_call("record", receipt)
            if stored is not None:
                result.extensions["task_recorded"] = True
        return result

    def _run_plan(self, request: NormalizedRequest, plan: Sequence[Any], deadline: float, execute: Any, *, start: int = 0) -> PlanOutcome:
        """Walk routes under one absolute deadline with retry, fallback, and
        circuit rules. Shared by factory setup and governed inference."""
        attempts: List[Dict[str, Any]] = []
        last_error: Optional[RouterError] = None
        for route_index in range(start, len(plan)):
            planned = plan[route_index]
            if route_index > start and time.monotonic() >= deadline:
                last_error = last_error or RouterError("provider_timeout", "The router invocation deadline was exhausted.")
                break
            if isinstance(planned, Route):
                route = planned
            else:
                candidate, fallback_reason = planned
                try:
                    # Fallback routes are built lazily and tolerantly: a candidate
                    # that cannot be built is skipped instead of failing the request.
                    route = self.policy.route(request, candidate, fallback_reason, prefer_candidate_model=True)
                except RouterError as error:
                    if error.details.get("vault_bound"):
                        # A vault-bound route that cannot resolve fails closed.
                        return PlanOutcome(attempts, error=error)
                    attempts.append({
                        "provider": _canonical_provider(candidate.get("provider")),
                        "model": candidate.get("model"),
                        "error_class": error.error_class,
                        "latency_ms": 0,
                        "retry": False,
                        "skipped": True,
                    })
                    continue
            route_id = f"{route.provider}:{route.model or '-'}:{route.capability}"
            if not self.runtime.circuit_allow(route_id):
                error = RouterError("provider_unavailable", "The selected provider route circuit is open.", transient=True)
                attempts.append({"provider": route.provider, "model": route.model, "error_class": error.error_class, "latency_ms": 0, "retry": False})
                last_error = error
                continue
            for retry in range(route.retries + 1):
                if time.monotonic() >= deadline:
                    last_error = RouterError("provider_timeout", "The router invocation deadline was exhausted.")
                    break
                attempt_started = time.monotonic()
                remaining_ms = int((deadline - attempt_started) * 1000)
                if remaining_ms <= 0:
                    last_error = RouterError("provider_timeout", "The router invocation deadline was exhausted.")
                    break
                attempt_route = replace(route, timeout_ms=min(route.timeout_ms, remaining_ms))
                try:
                    result = execute(self.registry.get(attempt_route), attempt_route)
                    # SDK timeouts are cooperative, not process cancellation.
                    # A provider ignoring its timeout must not become a late success.
                    if time.monotonic() >= deadline:
                        raise RouterError("provider_timeout", "The router invocation deadline was exhausted.", transient=True)
                    self.runtime.circuit_record(route_id, True)
                    return PlanOutcome(attempts, route=route, index=route_index, result=result)
                except RouterError as error:
                    self.runtime.circuit_record(route_id, False, error.error_class)
                    attempts.append({
                        "provider": route.provider,
                        "model": route.model,
                        "error_class": error.error_class,
                        "latency_ms": max(0, int((time.monotonic() - attempt_started) * 1000)),
                        "retry": retry < route.retries and error.transient,
                    })
                    last_error = error
                    if not error.transient:
                        return PlanOutcome(attempts, route=route, index=route_index, error=error)
                    if retry < route.retries:
                        continue
                    break
            if last_error and not last_error.transient:
                break
        error = last_error or RouterError("provider_unavailable", "No configured route completed the request.")
        return PlanOutcome(attempts, error=error, exhausted=True)

    def _outcome_metadata(self, request: NormalizedRequest, started: float, outcome: PlanOutcome, plan: Sequence[Any], **extra: Any) -> Dict[str, Any]:
        if outcome.route is None and not outcome.exhausted:
            return self._metadata(request, started, fallback_attempts=outcome.attempts, **extra)
        # Total-failure receipts carry the PRIMARY route identity in the headline
        # fields; fallback_attempts keeps the per-attempt truth.
        route = outcome.route if outcome.route is not None else plan[0]
        updates: Dict[str, Any] = {
            "selected_provider": route.provider,
            "selected_model": route.model,
            "route_reason": route.reason,
            "fallback_used": len(plan) > 1 if outcome.exhausted else outcome.index > 0,
            "fallback_attempts": outcome.attempts,
        }
        if outcome.result is not None:
            updates.update(provider_request_id=outcome.result.provider_request_id, usage=outcome.result.usage)
        updates.update(extra)
        return self._metadata(request, started, **updates)

    def dispatch(self, command: str, params: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        started = time.monotonic()
        request: Optional[NormalizedRequest] = None
        try:
            runtime_candidate = _as_dict(params).get("_runtime") if isinstance(params, Mapping) else None
            if runtime_candidate is not None and runtime_candidate is not self.runtime.raw:
                return Router(runtime_candidate).dispatch(command, {key: value for key, value in _as_dict(params).items() if key != "_runtime"})
            request = self.normalizer.normalize(command, params)
            if request.capability == "management":
                return self._management(request, started)
            primary = self.policy.route(request)
            fallback_specs = self.policy.fallback_candidates(primary, request)
            policy = _as_dict(self.config.get("policy"))
            budget_ms = _safe_int(policy.get("total_deadline_ms"), 120000, minimum=1)
            budget_ms = min(budget_ms, request.options.get("total_deadline_ms", budget_ms))
            deadline = started + (budget_ms / 1000.0)
            plan: List[Any] = [primary] + list(fallback_specs)
            outcome = self._run_plan(
                request, plan, deadline,
                lambda adapter, attempt_route: self._execute_adapter(adapter, attempt_route, request),
            )
            if outcome.error is not None:
                return self._failure(outcome.error, self._outcome_metadata(request, started, outcome, plan))
            route, result = outcome.route, outcome.result
            extensions = dict(result.extensions)
            metadata = self._outcome_metadata(
                request, started, outcome, plan,
                upstream_model=extensions.pop("upstream_model", None),
                upstream_provider=extensions.pop("upstream_provider", None),
            )
            if extensions:
                metadata["provider_extensions"] = extensions
            data = result.data
            if (
                request.command == "invoke_prompt"
                and _VERTEX_RUNNABLE_PROXY_CLASS is not None
                and isinstance(data, _VERTEX_RUNNABLE_PROXY_CLASS)
            ):
                # Factory success is not inference success: govern real calls
                # from the selected route onward under the same deadline.
                inference_plan = list(plan)
                inference_plan[outcome.index] = route
                data = type(data)(data._model, InferenceGovernor(self, request, inference_plan, outcome.index, deadline))
            if request.command == "invoke_search" and isinstance(data, Mapping):
                data = dict(data)
                provider_extensions = _as_dict(data.get("provider_extensions"))
                provider_extensions["router_receipt"] = {
                    key: metadata[key]
                    for key in (
                        "selected_provider",
                        "selected_model",
                        "resolved_route",
                        "decision_method",
                        "requested_profile",
                        "route_reason",
                        "fallback_used",
                        "provider_request_id",
                    )
                }
                # A gateway route also records the backend and the upstream the
                # gateway reported, kept apart from the route the router chose.
                for key in ("zdr_mode", "gateway"):
                    if key in metadata:
                        provider_extensions["router_receipt"][key] = copy.deepcopy(metadata[key])
                data["provider_extensions"] = provider_extensions
            message = "Route completed."
            if request.operation_mode == "factory":
                message = "Model loaded."
            elif request.capability == "video":
                message = "Video task operation completed."
            return self._success(data, message, metadata)
        except RouterError as error:
            return self._failure(error, self._metadata(request, started))
        except Exception:
            error = RouterError("internal_adapter_error", "The router could not complete the request.")
            return self._failure(error, self._metadata(request, started))


# Public connector commands.  The optional injected globals are intentionally
# resolved at call time because connector runtimes may attach them after import.
# The server contract injects `machina_router_runtime` (RouterRuntimeServices);
# `runtime` and the `_runtime` param remain as offline/test fallbacks.
def _router(params: Optional[Mapping[str, Any]]) -> Router:
    supplied = _as_dict(params).get("_runtime") if isinstance(params, Mapping) else None
    injected = supplied
    if injected is None:
        injected = globals().get("machina_router_runtime")
    if injected is None:
        injected = globals().get("runtime")
    return Router(injected)


def _dispatch(command: str, params: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    clean = dict(params or {})
    clean.pop("_runtime", None)
    return _router(params).dispatch(command, clean)


def invoke_prompt(params):
    return _dispatch("invoke_prompt", params)


def invoke_chat(params):
    return _dispatch("invoke_chat", params)


def completion_receipt(params):
    return _dispatch("completion_receipt", params)


def invoke_embedding(params):
    return _dispatch("invoke_embedding", params)


def embed_query(params):
    return _dispatch("embed_query", params)


def embed_documents(params):
    return _dispatch("embed_documents", params)


def list_models(params):
    return _dispatch("list_models", params)


def health(params):
    return _dispatch("health", params)


def invoke_search(params):
    return _dispatch("invoke_search", params)


def invoke_image(params):
    return _dispatch("invoke_image", params)


def generate_image(params):
    return _dispatch("generate_image", params)


def edit_image(params):
    return _dispatch("edit_image", params)


def invoke_video(params):
    return _dispatch("invoke_video", params)


def transcribe_audio_to_text(params):
    return _dispatch("transcribe_audio_to_text", params)


def invoke_transcribe(params):
    return _dispatch("invoke_transcribe", params)


def invoke_tts(params):
    return _dispatch("invoke_tts", params)


def get_text_to_speech(params):
    return _dispatch("get_text_to_speech", params)


def list_voices(params):
    return _dispatch("list_voices", params)


def get_voices(params):
    return _dispatch("get_voices", params)


def invoke_clone_instant_voice(params):
    return _dispatch("invoke_clone_instant_voice", params)


def invoke_train_pro_voice(params):
    return _dispatch("invoke_train_pro_voice", params)


def invoke_synthesize_custom_voice(params):
    return _dispatch("invoke_synthesize_custom_voice", params)


def invoke_music(params):
    return _dispatch("invoke_music", params)
