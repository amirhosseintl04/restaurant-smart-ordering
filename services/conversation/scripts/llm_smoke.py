"""Live check of the configured LLM and embedding providers (not run by tests).

Usage, from the repository root, with the variables exported in your shell (never commit them):

    export LLM_PROVIDER=openai LLM_API_BASE=https://host/v1 LLM_API_KEY=... \
           LLM_MODEL=... EMBEDDING_MODEL=... EMBEDDING_DIM=1024
    export SERVICE_NAME=conversation-service ORDER_BASE_URL=http://localhost:8000
    uv run python services/conversation/scripts/llm_smoke.py

It embeds one Persian sentence, asks for one structured completion, and prints latency and the
vector size. With LLM_PROVIDER=stub it exercises the offline stubs instead.
"""

import asyncio
import time

from conversation_service.api.settings import ConversationSettings
from conversation_service.application.llm_ports import ChatMessage
from conversation_service.infrastructure.llm.factory import (
    build_embedding_provider,
    build_llm_provider,
)

SCHEMA = {
    "type": "object",
    "title": "smoke",
    "properties": {"greeting": {"type": "string"}},
    "required": ["greeting"],
    "additionalProperties": False,
}


async def main() -> None:
    settings = ConversationSettings()  # type: ignore[call-arg]
    embeddings = build_embedding_provider(settings)
    llm = build_llm_provider(settings)

    started = time.monotonic()
    vectors = await embeddings.embed(["یه همبرگر مرغ با نوشابه میخوام"])
    elapsed = (time.monotonic() - started) * 1000
    print(f"embedding: {len(vectors[0])} floats in {elapsed:.0f} ms")

    result = await llm.complete_structured(
        [
            ChatMessage("system", "Answer with JSON only."),
            ChatMessage("user", 'Return {"greeting": "salam"}.'),
        ],
        SCHEMA,
        timeout=settings.llm_timeout_seconds,
        prompt_version="smoke-1",
    )
    print(
        f"completion: {dict(result.data)} in {result.latency_ms} ms, "
        f"tokens {result.prompt_tokens}/{result.completion_tokens}"
    )


if __name__ == "__main__":
    asyncio.run(main())
