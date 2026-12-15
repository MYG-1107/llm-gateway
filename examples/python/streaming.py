"""Stream completion events without buffering the full response."""

import os

from llm_gateway import GatewayClient


def main() -> None:
    api_key = os.environ["LLM_GATEWAY_API_KEY"]
    base_url = os.getenv("LLM_GATEWAY_BASE_URL", "http://localhost:8000")

    with GatewayClient(api_key, base_url=base_url) as client:
        for event in client.stream_chat_completion(
            {
                "messages": [
                    {"role": "user", "content": "Explain server-sent events in one paragraph."}
                ],
                "max_tokens": 160,
            }
        ):
            for choice in event.get("choices", []):
                text = choice.get("delta", {}).get("content")
                if text:
                    print(text, end="", flush=True)
    print()


if __name__ == "__main__":
    main()
