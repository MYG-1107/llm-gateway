"""Minimal synchronous client example."""

import os

from llm_gateway import GatewayClient


def main() -> None:
    api_key = os.environ["LLM_GATEWAY_API_KEY"]
    base_url = os.getenv("LLM_GATEWAY_BASE_URL", "http://localhost:8000")

    with GatewayClient(api_key, base_url=base_url) as client:
        completion = client.create_chat_completion(
            {
                "messages": [
                    {"role": "user", "content": "Explain why an LLM gateway is useful."}
                ],
                "max_tokens": 160,
            }
        )

    print(completion.choices[0].message.get("content", ""))


if __name__ == "__main__":
    main()
