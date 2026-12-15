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
    Accept: "application/json",
  },
  body: JSON.stringify({
    messages: [{ role: "user", content: "Explain an LLM gateway in two sentences." }],
    max_tokens: 120,
  }),
});

if (!response.ok) {
  const body: unknown = await response.json().catch(() => ({}));
  throw new Error("Gateway request failed (" + response.status + "): " + JSON.stringify(body));
}

const completion = (await response.json()) as {
  id: string;
  model: string;
  choices: Array<{ message: { role: string; content: string | null } }>;
  usage: { total_tokens: number };
};

console.log(completion.choices[0]?.message.content ?? "");
console.log("Model: " + completion.model + "; tokens: " + completion.usage.total_tokens);
