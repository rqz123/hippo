"""
AI provider factory: local or cloud per Hippo's AI setting "vision".

local = OCR + rules + Earshot's Qwen on this machine (providers/local_provider.py);
cloud = OpenAI (or Gemini via AI_PROVIDER). The setting is read for every receipt.
"receipt_check" (off by default) sends the receipts the local reader is unsure of to the cloud.
"""

import logging
import os

from services.ai.receipt_ai_provider import ReceiptAIProvider
from shared import local_ai

logger = logging.getLogger(__name__)


def _cloud_provider() -> ReceiptAIProvider:
    provider_name = os.getenv('AI_PROVIDER', '').lower().strip()
    if not provider_name:
        provider_name = 'openai' if os.getenv('OPENAI_API_KEY') else 'gemini'
    if provider_name == 'gemini':
        from services.ai.providers.gemini_provider import GeminiProvider
        return GeminiProvider()
    if provider_name == 'openai':
        from services.ai.providers.openai_provider import OpenAIProvider
        return OpenAIProvider()
    raise ValueError(f"Unknown AI provider: {provider_name}")


class SettingProvider(ReceiptAIProvider):
    """Picks the local or the cloud provider per call, following the AI setting."""

    def __init__(self):
        self._providers: dict[str, ReceiptAIProvider] = {}

    def _get(self, mode: str) -> ReceiptAIProvider:
        if mode not in self._providers:
            if mode == 'local':
                from services.ai.providers.local_provider import LocalReceiptProvider
                self._providers[mode] = LocalReceiptProvider()
            else:
                self._providers[mode] = _cloud_provider()
        return self._providers[mode]

    async def extract_receipt_data(self, image_content: bytes, mime_type: str):
        mode = await local_ai.amode('vision')
        result = await self._get(mode).extract_receipt_data(image_content, mime_type)
        # "receipt_check" on (stored as "cloud"; off by default): a receipt the local reader is
        # unsure of goes to the cloud model. Off: it is only marked, and a person may ask for the
        # check per receipt (POST /receipts/{id}/cloud-check).
        if mode == 'local' and result.doubts and await local_ai.amode('receipt_check') == 'cloud':
            try:
                checked = await self._get('cloud').extract_receipt_data(image_content, mime_type)
                logger.info("unsure of %s: read again by %s", ",".join(result.doubts), checked.read_by)
                return checked
            except Exception as exc:
                logger.warning("cloud check failed (%s); keeping the local reading", exc)
        return result

    def validate_configuration(self) -> bool:
        return True

    @property
    def provider_name(self) -> str:
        return 'setting'


def get_ai_provider() -> ReceiptAIProvider:
    """The receipt AI provider (local / cloud chosen per receipt)."""
    return SettingProvider()


def cloud_checker() -> ReceiptAIProvider:
    """The cloud reader used to check one receipt on request (OpenAI, RECEIPT_MODEL)."""
    from services.ai.providers.openai_provider import OpenAIProvider
    return OpenAIProvider()
