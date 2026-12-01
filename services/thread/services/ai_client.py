"""Language-model client for Thread, local or cloud per Hippo's AI setting ("chat").

local = Earshot's loaded Qwen on this machine (shared/local_ai.py); cloud = OpenAI.
``client().chat.completions.create(...)`` works like AsyncOpenAI's.
No silent fallback from local to cloud: LocalUnavailable is raised.
"""

import os
from types import SimpleNamespace

from openai import AsyncOpenAI

from shared import local_ai
from shared.local_ai import LocalUnavailable  # noqa: F401  (re-exported for callers)

_cloud: AsyncOpenAI | None = None


async def mode(feature: str = "chat") -> str:
    return await local_ai.amode(feature)


def _reply(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class _Completions:
    async def create(self, model, messages, response_format=None, max_tokens=None, temperature=None, **kw):
        if await mode("chat") == "local":
            return _reply(await local_ai.achat(messages, response_format, max_tokens, temperature))
        global _cloud
        if _cloud is None:
            _cloud = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
        extra = {k: v for k, v in (("response_format", response_format), ("max_tokens", max_tokens),
                                   ("temperature", temperature)) if v is not None}
        return await _cloud.chat.completions.create(model=model, messages=messages, **extra, **kw)


class _Client:
    def __init__(self):
        self.chat = SimpleNamespace(completions=_Completions())


_client = _Client()


def client() -> _Client:
    return _client
