import test from "node:test";
import assert from "node:assert/strict";
import { createSkillSourceChangeHandler } from "../skillSource/sourceChange";

test("skill source change handler refreshes immediately and debounces fixture compose", async () => {
  let refreshWorkshop = 0;
  let refreshProblems = 0;
  let refreshCatalog = 0;
  let composeFixture = 0;
  let scheduled: (() => void) | undefined;
  let cleared = 0;

  const handler = createSkillSourceChangeHandler(
    {
      refreshWorkshop: () => {
        refreshWorkshop += 1;
      },
      refreshProblems: () => {
        refreshProblems += 1;
      },
      refreshCatalog: () => {
        refreshCatalog += 1;
      },
      composeFixture: () => {
        composeFixture += 1;
      },
    },
    {
      debounceMs: 10,
      setTimeoutFn: ((callback: () => void) => {
        scheduled = callback;
        return 1;
      }) as unknown as typeof setTimeout,
      clearTimeoutFn: (() => {
        cleared += 1;
      }) as unknown as typeof clearTimeout,
    },
  );

  handler.handleChange();
  handler.handleChange();
  await new Promise<void>((resolve) => setImmediate(resolve));

  assert.equal(refreshWorkshop, 2);
  assert.equal(refreshProblems, 2);
  assert.equal(refreshCatalog, 2);
  assert.equal(cleared, 1);
  assert.equal(composeFixture, 0);

  scheduled?.();
  await Promise.resolve();
  assert.equal(composeFixture, 1);
});

test("skill source changes invalidate immediately and schedule diagnostics after fast prep", async () => {
  const order: string[] = [];
  let finishFast!: () => void;
  let finishCatalog!: () => void;
  const fastReady = new Promise<void>((resolve) => {
    finishFast = resolve;
  });
  const catalogReady = new Promise<void>((resolve) => {
    finishCatalog = resolve;
  });
  const handler = createSkillSourceChangeHandler({
    invalidateDiagnostics: () => {
      order.push("invalidate");
    },
    refreshFast: async () => {
      order.push("fast:start");
      await fastReady;
      order.push("fast:done");
    },
    scheduleDiagnostics: () => {
      order.push("diagnostics:schedule");
    },
    refreshCatalog: async () => {
      order.push("catalog:start");
      await catalogReady;
      order.push("catalog:done");
    },
  });

  handler.handleChange();

  assert.deepEqual(order, ["invalidate", "fast:start", "catalog:start"]);
  finishFast();
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.deepEqual(order, [
    "invalidate",
    "fast:start",
    "catalog:start",
    "fast:done",
  ], "diagnostics waits for independent catalog preparation too");
  finishCatalog();
  await new Promise<void>((resolve) => setImmediate(resolve));

  assert.deepEqual(order, [
    "invalidate",
    "fast:start",
    "catalog:start",
    "fast:done",
    "catalog:done",
    "diagnostics:schedule",
  ]);
});
