"""What Buzz needs to know about OpenAI's own API, as opposed to the servers that
are compatible with it."""

import logging
from typing import Any
from urllib.parse import urlsplit

# Chat models for when the user has not chosen one. The next one is used when
# OpenAI has retired a model. chat-latest is not tied to a version, so it is
# there for versions of Buzz that outlive the others.
CHAT_MODELS = ("gpt-6-luna", "chat-latest")

# (base URL, model) that was not found, to not repeat it for every request
_missing_models = set()


def is_openai_url(base_url: Any) -> bool:
    """Whether requests go to OpenAI itself, regional hosts included. An empty
    URL is the default one, which is OpenAI."""
    if not base_url:
        return True
    url = str(base_url).strip()
    host = urlsplit(url if "://" in url else f"//{url}").hostname or ""
    return host == "api.openai.com" or host.endswith(".api.openai.com")


def create_chat_completion(client, **options):
    """Request a chat completion from the first of ``CHAT_MODELS`` available."""
    base_url = str(client.base_url)
    last = CHAT_MODELS[-1]
    for model in CHAT_MODELS:
        if (base_url, model) in _missing_models and model != last:
            continue
        try:
            return client.chat.completions.create(model=model, **options)
        except Exception as exc:
            if getattr(exc, "code", None) != "model_not_found" or model == last:
                raise
            logging.warning("Chat model %s is not available", model)
            _missing_models.add((base_url, model))
