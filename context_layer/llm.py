"""Chat-model factory. The provider is chosen by configuration, not code.

| ``LLM_PROVIDER`` | Uses | Settings (environment variables) |
|---|---|---|
| ``openai`` | OpenAI API | ``LLM_API_KEY``, ``LLM_MODEL`` |
| ``gateway`` | any OpenAI-compatible gateway (API Management, an internal LLM gateway, …) | ``LLM_BASE_URL``, ``LLM_API_KEY``, ``LLM_API_KEY_HEADER`` (default ``Authorization: Bearer``), ``LLM_MODEL`` |
| ``azure_openai`` | Azure OpenAI directly | ``AZURE_OPENAI_ENDPOINT``, ``AZURE_OPENAI_DEPLOYMENT``, ``AZURE_OPENAI_API_VERSION``, and either ``LLM_API_KEY`` or Microsoft Entra ID (``AZURE_OPENAI_USE_ENTRA_ID=true`` + ``pip install azure-identity``); ``LLM_MODEL`` = the model behind the deployment (for cost) |

``LLM_MODEL`` is also the name the token ledger prices (``ledger.PRICES``).
"""

from __future__ import annotations

import os
from typing import Optional

from langchain_core.language_models.chat_models import BaseChatModel

DEFAULT_MODEL = "gpt-4o-mini"
VALID_PROVIDERS = {"openai", "gateway", "azure_openai"}


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def get_chat_model(provider: str, api_key: Optional[str], model: Optional[str] = None,
                   temperature: float = 0.0) -> BaseChatModel:
    if provider not in VALID_PROVIDERS:
        raise ValueError(f"Unsupported provider '{provider}'. Must be one of: {', '.join(sorted(VALID_PROVIDERS))}")
    model = model or DEFAULT_MODEL

    if provider == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=model, api_key=api_key, temperature=temperature)

    if provider == "gateway":
        from langchain_openai import ChatOpenAI
        base_url = _env("LLM_BASE_URL")
        if not base_url:
            raise ValueError("LLM_PROVIDER=gateway needs LLM_BASE_URL (the gateway's OpenAI-compatible /v1 URL)")
        header = _env("LLM_API_KEY_HEADER")
        if header:   # e.g. "api-key" (API Management style): the key goes in that header
            return ChatOpenAI(model=model, api_key="unused", base_url=base_url,
                              default_headers={header: api_key or ""}, temperature=temperature)
        return ChatOpenAI(model=model, api_key=api_key, base_url=base_url, temperature=temperature)

    # azure_openai
    from langchain_openai import AzureChatOpenAI
    kw = dict(azure_endpoint=_env("AZURE_OPENAI_ENDPOINT"), azure_deployment=_env("AZURE_OPENAI_DEPLOYMENT"),
              api_version=_env("AZURE_OPENAI_API_VERSION", "2024-10-21"), temperature=temperature, model=model)
    if not kw["azure_endpoint"] or not kw["azure_deployment"]:
        raise ValueError("LLM_PROVIDER=azure_openai needs AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT")
    if (_env("AZURE_OPENAI_USE_ENTRA_ID", "false")).lower() == "true":
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        kw["azure_ad_token_provider"] = get_bearer_token_provider(
            DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default")
    else:
        kw["api_key"] = api_key
    return AzureChatOpenAI(**kw)
