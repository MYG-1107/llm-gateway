"""Minimal asynchronous client example."""

import asyncio
import os

from llm_gateway import AsyncGatewayClient


async def main() -> None:
    api_key = os.environ["LLM_GATEWAY_API_KEY"]
    base_url = os.getenv("LLM_GATEWAY_BASE_URL", "http://localhost:8000")

    async with AsyncGatewayClient(api_key, base_url=base_url) as client:
        completion = await client.create_chat_completion(
            {
                "messages": [
                    {"role": "user", "content": "Give me three API design principles."}
                ],
                "max_tokens": 160,
            }
        )

    print(completion.choices[0].message.get("content", ""))


if __name__ == "__main__":
    asyncio.run(main())
