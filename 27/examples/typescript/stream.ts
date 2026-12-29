const baseUrl = process.env.LLM_GATEWAY_BASE_URL ?? "http://localhost:8000";
const apiKey = process.env.LLM_GATEWAY_API_KEY;

if (!apiKey) {
  throw new Error("Set LLM_GATEWAY_API_KEY before running this example.");
}

const response = await fetch(new URL("/v1/chat/completions", baseUrl), {
  method: "POST",
  headers: {
    Authorization: "Bearer " + apiKey,
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  },
  body: JSON.stringify({
    messages: [{ role: "user", content: "Describe streaming responses in one paragraph." }],
    max_tokens: 180,
    stream: true,
  }),
});

if (!response.ok) {
  const body: unknown = await response.json().catch(() => ({}));
  throw new Error("Gateway stream failed (" + response.status + "): " + JSON.stringify(body));
}
if (!response.body) {
  throw new Error("The gateway response did not include a readable stream.");
}

const reader = response.body.getReader();
const decoder = new TextDecoder();
let buffer = "";

function handleEvent(block: string): boolean {
  const data = block
    .split(/\r?\n/)
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).replace(/^ /, ""))
    .join("\n");

  if (!data) return false;
  if (data === "[DONE]") return true;

  const event = JSON.parse(data) as {
    choices?: Array<{ delta?: { content?: string } }>;
    error?: { message?: string; code?: string };
  };

  if (event.error) {
    throw new Error(event.error.message ?? event.error.code ?? "Gateway stream failed.");
  }

  for (const choice of event.choices ?? []) {
    const content = choice.delta?.content;
    if (content) process.stdout.write(content);
  }
  return false;
}

try {
  let finished = false;
  while (!finished) {
    const { value, done } = await reader.read();
    buffer = (buffer + decoder.decode(value, { stream: !done })).replace(/\r\n/g, "\n");

    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const block = buffer.slice(0, boundary).replace(/\r$/, "");
      buffer = buffer.slice(boundary + 2);
      finished = handleEvent(block);
      if (finished) break;
      boundary = buffer.indexOf("\n\n");
    }

    if (done) {
      if (buffer.trim()) finished = handleEvent(buffer);
      break;
    }
  }
  process.stdout.write("\n");
} finally {
  reader.releaseLock();
}
