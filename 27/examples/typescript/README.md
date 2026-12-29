# TypeScript examples

These examples use the Node.js 20+ built-in fetch API. They are server-side examples:
never expose a team gateway API key in browser JavaScript or a public frontend bundle.

From this directory:

~~~bash
npm install
npm run typecheck
~~~

Set the gateway URL and a team API key in the process environment:

~~~powershell
$env:LLM_GATEWAY_BASE_URL = "http://localhost:8000"
$env:LLM_GATEWAY_API_KEY = "lgw_your_team_key"
~~~

~~~bash
export LLM_GATEWAY_BASE_URL="http://localhost:8000"
export LLM_GATEWAY_API_KEY="lgw_your_team_key"
~~~

Run with a TypeScript runner such as tsx:

~~~bash
npx tsx chat.ts
npx tsx stream.ts
~~~

The examples call the documented /v1/chat/completions endpoint directly. They are integration
examples, not a separately published TypeScript SDK. The streaming example consumes SSE chunks
incrementally and handles the [DONE] marker and streamed error frames.
