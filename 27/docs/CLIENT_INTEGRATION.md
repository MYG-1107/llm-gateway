# Client SDK and integration guide

This guide shows how to call the gateway from Python and TypeScript. All examples use a team API
key. Provider credentials remain on the gateway and are never sent by client applications.

## 1. Start the gateway and create a team key

Start the local stack using the main README. Create a team and key through the admin API as
described in the README's team provisioning section.

The plaintext team key is returned once. Put it in a secret manager or a local environment
variable. Do not commit it to source control, print it in logs, or put it in browser code.

~~~bash
export LLM_GATEWAY_BASE_URL="http://localhost:8000"
export LLM_GATEWAY_API_KEY="lgw_your_team_key"
~~~

PowerShell:

~~~powershell
$env:LLM_GATEWAY_BASE_URL = "http://localhost:8000"
$env:LLM_GATEWAY_API_KEY = "lgw_your_team_key"
~~~

## 2. Install and use the Python client

The client is included in this repository. From a clone of the repository:

~~~bash
python -m pip install -e .
~~~

Synchronous request:

~~~python
import os
from llm_gateway import GatewayClient

with GatewayClient(
    os.environ["LLM_GATEWAY_API_KEY"],
    base_url=os.getenv("LLM_GATEWAY_BASE_URL", "http://localhost:8000"),
) as client:
    result = client.create_chat_completion({
        "messages": [{"role": "user", "content": "Summarize event-driven architecture."}],
        "max_tokens": 200,
    })

print(result.choices[0].message.get("content"))
print(result.usage.total_tokens)
~~~

Asynchronous request:

~~~python
import asyncio
import os
from llm_gateway import AsyncGatewayClient

async def main():
    async with AsyncGatewayClient(
        os.environ["LLM_GATEWAY_API_KEY"],
        base_url=os.getenv("LLM_GATEWAY_BASE_URL", "http://localhost:8000"),
    ) as client:
        result = await client.create_chat_completion({
            "messages": [{"role": "user", "content": "Explain API versioning."}],
            "max_tokens": 200,
        })
        print(result.choices[0].message.get("content"))

asyncio.run(main())
~~~

List configured models:

~~~python
models = client.list_models()
for model in models.data:
    print(model.id, model.owned_by)
~~~

The response models allow additive fields from newer gateway versions. The request payload is a
mapping that follows the gateway's OpenAI-compatible chat-completion schema.

## 3. Stream tokens

The Python client parses Server-Sent Events and yields JSON event dictionaries:

~~~python
with GatewayClient(os.environ["LLM_GATEWAY_API_KEY"]) as client:
    for event in client.stream_chat_completion({
        "messages": [{"role": "user", "content": "Explain SSE briefly."}],
        "max_tokens": 150,
    }):
        for choice in event.get("choices", []):
            text = choice.get("delta", {}).get("content")
            if text:
                print(text, end="", flush=True)
~~~

The asynchronous counterpart is an async iterator:

~~~python
async with AsyncGatewayClient(os.environ["LLM_GATEWAY_API_KEY"]) as client:
    async for event in client.stream_chat_completion({
        "messages": [{"role": "user", "content": "Explain async streaming."}],
        "max_tokens": 150,
    }):
        for choice in event.get("choices", []):
            text = choice.get("delta", {}).get("content")
            if text:
                print(text, end="", flush=True)
~~~

The iterator yields decoded JSON events and stops at [DONE]. Streamed gateway error frames raise
GatewayAPIError. If you stop consuming early, close the iterator (or finish its context) so the
HTTP response can be released.

## 4. TypeScript / Node.js integration

The examples/typescript directory contains plain fetch examples for Node.js 20+. They show one
non-streaming request and one streaming request. They are examples rather than a separately
published TypeScript package.

~~~bash
cd examples/typescript
npm install
npm run typecheck
npx tsx chat.ts
npx tsx stream.ts
~~~

The TypeScript examples read LLM_GATEWAY_API_KEY from the server process environment. Do not
ship this key to browsers, mobile apps, or other untrusted clients. For a public frontend, call a
backend you control and keep the gateway key server-side.

## 5. Errors and operational behavior

The Python package exposes these exception types:

- GatewayAPIError: HTTP error or an error event inside an SSE stream. It exposes status_code,
  error, message, and body. status_code is None for an error delivered after a stream has started.
- GatewayConnectionError: network or connection failure while making the request.
- GatewayProtocolError: malformed JSON or SSE data that does not match the client protocol.
- GatewayError: common base class.

Handle HTTP 401 as an invalid, inactive, or expired key; 403 as a permission or team-policy
rejection; 429 as a quota rejection and inspect the response's Retry-After header when using
the lower-level HTTP interface. A 5xx response may be transient, but the SDK does not retry
automatically.

The client deliberately does not retry requests automatically. A retry after a network timeout
can duplicate billable work if the server completed the request but the response was lost. For
non-streaming chat completions, pass a stable idempotency_key when retrying the same logical
operation:

~~~python
result = client.create_chat_completion(
    {"messages": [{"role": "user", "content": "Generate a short summary."}]},
    idempotency_key="summary-job-2026-001",
)
~~~

The same key must not be reused for a different payload. Idempotency support is for non-streaming
requests; do not assume streamed requests can be replayed.

## 6. Tool calling and structured outputs

The gateway transports provider-neutral function definitions and tool-call results. It does not
execute application functions on behalf of callers. Your application must validate the returned
tool name and arguments, apply its own authorization rules, execute only approved functions, and
append the tool result to the next chat request.

Structured-output requests use the gateway's JSON Schema response_format envelope. The team
policy and provider/model capabilities still apply; the SDK does not bypass gateway authorization,
quotas, or budget controls.

## 7. Connection lifecycle and configuration

- Use a GatewayClient context manager or an AsyncGatewayClient context manager to close connection pools.
- The default base URL is http://localhost:8000; set base_url for your deployed gateway.
- The default request timeout is 30 seconds; set timeout for your workload.
- Pass extra_headers for trace or correlation headers. The SDK manages Authorization and rejects
  attempts to override it.
- An injected httpx client or transport can be used for custom networking and tests.

The SDK is a lightweight HTTP client. Provider selection, model allowlists, rate limits, budget
reservations, routing, and billing remain enforced by the gateway API.
