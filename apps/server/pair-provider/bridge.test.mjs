import assert from "node:assert/strict";
import test from "node:test";
import { complete } from "./bridge.mjs";

const input = {
  provider: "go", model: "deepseek-v4.1-flash", key: "synthetic-key",
  messages: [{role:"system", content:"仅输出 JSON"}, {role:"user", content:"检查连接"}],
  session: "jobA", timeout: 2000,
};
function sse(end = "stop") {
  const events = [
    {delta:{content:'{"ok":'}}, {delta:{content:"true}"}},
    {delta:{},finish_reason:end},
  ].map(choice => "data: " + JSON.stringify({choices:[{index:0, ...choice}]}) + "\n\n");
  return new Response(events.join("") + "data: [DONE]\n\n", {
    headers: {"Content-Type":"text/event-stream"},
  });
}

test("Go uses the official PAIR adapter for all stages and scopes its session to the job and key", async () => {
  const requests = [];
  for (const change of [{}, {}, {session:"jobB"}, {key:"rotated"}]) {
    const reply = await complete({...input, ...change}, (url, init) => {
      requests.push({url, ...init});
      return sse();
    });
    assert.deepEqual(reply, {content:'{"ok":true}'});
  }
  assert.equal(requests.length, 4);
  const sessions = requests.map(r => new Headers(r.headers).get("x-opencode-session"));
  assert.match(sessions[0], /^pair-[0-9a-f]{64}$/);
  assert.equal(sessions[0], sessions[1]);
  assert.equal(new Set(sessions).size, 3);
  const {url, headers, redirect, body} = requests[0];
  assert.equal(String(url), "https://opencode.ai/inference/go/openai/v1/chat/completions");
  assert.equal(new Headers(headers).get("user-agent"), "ReqPilotX/3.0");
  assert.equal(new Headers(headers).get("authorization"), "Bearer synthetic-key");
  assert.equal(redirect, "error");
  const payload = JSON.parse(body);
  assert.equal(payload.model, input.model);
  assert.equal(payload.stream, true);
  assert.equal(payload.messages[0].role, "system");
  assert.ok(!payload.tools);
  assert.ok(!body.includes(input.key));
});

test("Bailian respects the selected model without leaking Go options", async () => {
  const reply = await complete({...input, provider:"qwen", model:"qwen3.8-flash"}, (url, init) => {
    assert.equal(String(url), "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions");
    assert.equal(JSON.parse(init.body).model, "qwen3.8-flash");
    assert.equal(new Headers(init.headers).get("x-opencode-session"), null);
    return sse();
  });
  assert.deepEqual(reply, {content:'{"ok":true}'});
});

test("no partial output, credentials, or provider error text crosses the process boundary", async () => {
  assert.deepEqual(await complete(input, () => sse("length")), {error:"length"});
  assert.ok((await complete(input, () => sse(null))).error);
  let calls = 0;
  const reply = await complete(input, () => {
    calls++;
    return new Response(JSON.stringify({error:{message:"synthetic-key"}}),
      {status:429, headers:{"Retry-After":"3"}});
  });
  assert.equal(calls, 1);
  assert.deepEqual(reply, {error:"http", status:429, retryAfter:"3"});
  assert.deepEqual(await complete(input, () => { throw new DOMException("test", "TimeoutError"); }), {error:"timeout"});
  assert.deepEqual(await complete({...input, model:"not-approved"}, () => {calls++;}), {error:"configuration"});
  assert.equal(calls, 1);
});
