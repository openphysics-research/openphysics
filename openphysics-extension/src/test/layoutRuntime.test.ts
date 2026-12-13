import assert from "node:assert/strict";
import test from "node:test";
import { BackendClient, BackendHttpError } from "../backendClient";
import { LayoutRuntimeRegistration, type LayoutRuntimeConfig } from "../layoutRuntime";

const config: LayoutRuntimeConfig = {
  node_executable: "/opt/code/code",
  electron: true,
  idle_timeout_minutes: 180,
};

test("runtime registration coalesces concurrent refreshes and renews after daemon restart", async () => {
  const calls: unknown[] = [];
  const client = {
    connectionGeneration: "first",
    configureLayoutRuntime: async (value: unknown) => { calls.push(value); },
  };
  const registration = new LayoutRuntimeRegistration();
  await Promise.all(Array.from({ length: 6 }, () => registration.ensure(client, config)));
  assert.deepEqual(calls, [config]);
  client.connectionGeneration = "replacement";
  await registration.ensure(client, config);
  assert.deepEqual(calls, [config, config]);
});

test("changed timeout waits for the previous registration and is not overwritten", async () => {
  const calls: LayoutRuntimeConfig[] = [];
  let finishFirst!: () => void;
  const firstPending = new Promise<void>(resolve => { finishFirst = resolve; });
  const client = {
    connectionGeneration: "daemon",
    configureLayoutRuntime: async (value: LayoutRuntimeConfig) => {
      calls.push(value);
      if (calls.length === 1) await firstPending;
    },
  };
  const registration = new LayoutRuntimeRegistration();
  const first = registration.ensure(client, config);
  const shorter = { ...config, idle_timeout_minutes: 5 };
  const second = registration.ensure(client, shorter);
  await Promise.resolve();
  assert.deepEqual(calls, [config]);
  finishFirst();
  await Promise.all([first, second]);
  assert.deepEqual(calls, [config, shorter]);
  await registration.ensure(client, shorter);
  assert.equal(calls.length, 2);
});

test("failed registration remains retryable; explicit native retry is never coalesced away", async () => {
  const calls: unknown[] = [];
  const failure = new Error("disconnected");
  const client = {
    connectionGeneration: "daemon",
    configureLayoutRuntime: async (value: unknown) => {
      calls.push(value);
      if (calls.length === 1) throw failure;
    },
  };
  const registration = new LayoutRuntimeRegistration();
  await assert.rejects(registration.ensure(client, config), error => error === failure);
  await registration.ensure(client, config);
  await registration.ensure(client, config, true);
  await registration.ensure(client, config);
  assert.deepEqual(calls, [config, config, { ...config, retry_native: true }]);
});

test("an older daemon missing the endpoint is remembered but explicit retry reports the error", async () => {
  let calls = 0;
  const missing = new BackendHttpError(404, "Not Found");
  const client = {
    connectionGeneration: "older-daemon",
    configureLayoutRuntime: async () => { ++calls; throw missing; },
  };
  const registration = new LayoutRuntimeRegistration();
  await registration.ensure(client, config);
  await registration.ensure(client, config);
  assert.equal(calls, 1);
  await assert.rejects(registration.ensure(client, config, true), error => error === missing);
  assert.equal(calls, 2);
});

test("runtime configuration uses the authenticated control endpoint without activating layout", async () => {
  const calls: unknown[] = [];
  const client = new BackendClient("http://127.0.0.1:1234", {
    token: "test-only-token",
    fetchImpl: async (input, init) => {
      calls.push({
        path: new URL(String(input)).pathname,
        method: init?.method,
        authorization: new Headers(init?.headers).get("authorization"),
        body: JSON.parse(String(init?.body)),
      });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    },
  });
  await new LayoutRuntimeRegistration().ensure(client, config);
  assert.deepEqual(calls, [{
    path: "/graph/layout/runtime", method: "POST",
    authorization: "Bearer test-only-token", body: config,
  }]);
});
