// One bounded chat request over stdin/stdout. No listening port, prompt files or shell arguments.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { createProviderService } from "@pair/llm-provider";
import { createBeijingBailianAdapter } from "@pair/llm-provider/bailian";
import { createOpenCodeGoAdapter } from "@pair/llm-provider/opencode-go";

export async function complete({ provider, model, key, messages, session, timeout }, send = fetch) {
  const signal = AbortSignal.timeout(timeout);
  let failure;
  async function transport(url, init) {
    // Python owns the retry budget. Never expose the remote error body to the UI.
    try {
      const response = await send(url, init);
      if (!response.ok) {
        failure = {error: "http", status: response.status, retryAfter: response.headers.get("retry-after")};
        if (response.status === 400) {
          const body = await response.clone().json().catch(() => null);
          if (body?.error?.code === "context_length_exceeded") failure.error = "length";
        }
      }
      return response;
    } catch (e) {
      failure = {error: signal.aborted || e?.name === "TimeoutError" ? "timeout" : "network"};
      throw e;
    }
  }
  try {
    const options = {getApiKey: () => key, transport};
    let adapter, platform;
    if (provider === "go") {
      platform = "opencode-go";
      adapter = createOpenCodeGoAdapter({
        ...options, userAgent: "ReqPilotX/3.0", models: [model],
        sessionNamespace: createHash("sha256").update(key).digest("hex"),
      });
    } else if (provider === "qwen") {
      platform = "qwen-bailian";
      adapter = createBeijingBailianAdapter({
        ...options, models: [{id: model, contextWindow: 32768, maxTokens: 4096}],
      });
    } else return {error: "configuration"};
    const service = createProviderService({[platform]: adapter});
    const events = service.streamChat({
      model: platform + "/" + model, messages, stream: true,
    }, {sessionId: session, signal});
    let content = "";
    for await (const event of events) {
      if (event.type === "text-delta") content += event.text;
      else if (event.type === "done" && event.reason === "stop" && content.trim()) return {content};
      else return {error: event.reason === "length" ? "length" : "invalid"};
    }
    return {error: "invalid"};
  } catch (error) {
    if (signal.aborted) return {error: "timeout"};
    if (failure) return failure;
    return {error: /CONFIG_INVALID|MODEL_INVALID|REQUEST_INVALID|MODEL_NOT_ALLOWED/.test(error.message)
      ? "configuration" : "invalid"};
  }
}

if (import.meta.main) {
  try {
    const input = JSON.parse(readFileSync(0, "utf8"));
    process.stdout.write(JSON.stringify(await complete(input)));
  } catch {
    process.stdout.write('{"error":"configuration"}');
  }
}
