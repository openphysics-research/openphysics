import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { BackendClient, BackendHttpError } from "../backendClient";

test("BackendClient reads JSON responses", async () => {
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async () => new Response(JSON.stringify({
      ok: true,
      initialized: true,
      fingerprint_salt: "salt",
      project_fingerprint: "digest",
      db_path: ".openphysics/graph.db"
    }), { status: 200 })
  });

  const health = await client.health();

  assert.equal(health.ok, true);
  assert.equal(health.initialized, true);
});

test("blessDispatch posts only the refusal ID to the encoded target route", async () => {
  const calls: unknown[] = [];
  const refusal = { ok: false, errors: [{ message: "This dispatch request has expired." }] };
  const client = new BackendClient("http://127.0.0.1", {
    fetchImpl: async (url, init) => {
      calls.push([init?.method, new URL(String(url)).pathname, JSON.parse(String(init?.body))]);
      return Response.json(refusal);
    },
  });

  assert.ok("blessDispatch" in client && typeof client.blessDispatch === "function");
  assert.deepEqual(await client.blessDispatch("target A/B", "refusal-1"), refusal);
  assert.deepEqual(calls, [["POST", "/target/target%20A%2FB/bless-dispatch", { refusal_id: "refusal-1" }]]);
});

test("BackendClient maps readiness revalidation to standard no-cache request semantics", async () => {
  const observed: Array<{ path: string; cacheControl: string | null }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (input, init) => {
      observed.push({
        path: new URL(String(input)).pathname,
        cacheControl: new Headers(init?.headers).get("cache-control"),
      });
      return new Response(JSON.stringify({
        project_root: "/tmp/project",
        provider: null,
        overall_status: "ready",
        checks: [],
        setup_actions: [],
      }), { status: 200 });
    },
  });

  await client.readiness();
  await client.readiness({ revalidate: true });

  assert.deepEqual(observed, [
    { path: "/readiness", cacheControl: null },
    { path: "/readiness", cacheControl: "no-cache" },
  ]);
});

test("BackendClient recomputes native layout through the coordinator", async () => {
  let observed: { path: string; method: string | undefined; body: string | undefined } | undefined;
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (input, init) => {
      observed = {
        path: new URL(String(input)).pathname,
        method: init?.method,
        body: init?.body?.toString(),
      };
      return new Response(JSON.stringify({ status: "ready", revision: 4, updating: true }), { status: 200 });
    },
  });

  const snapshot = await client.recomputeNativeLayout("graph-client-1");

  assert.deepEqual(observed, {
    path: "/graph/layout/recompute",
    method: "POST",
    body: JSON.stringify({ client_id: "graph-client-1" }),
  });
  assert.equal(snapshot.updating, true);
});

test("BackendClient host reports outlive the generic timeout without duplicate requests", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const exercise = async (
    invoke: (client: BackendClient) => Promise<unknown>,
    body: unknown,
  ): Promise<void> => {
    let requestCount = 0;
    let release = (_response: Response): void => undefined;
    let observedSignal: AbortSignal | undefined;
    const client = new BackendClient("http://openphysics.test", {
      timeoutMs: 2,
      fetchImpl: async (_input, init) => {
        requestCount += 1;
        observedSignal = init?.signal as AbortSignal | undefined;
        return new Promise<Response>((resolve, reject) => {
          release = resolve;
          observedSignal?.addEventListener("abort", () => {
            reject(new DOMException("aborted", "AbortError"));
          }, { once: true });
        });
      },
    });

    const outcome = invoke(client).then(
      value => ({ value, error: undefined }),
      error => ({ value: undefined, error }),
    );
    t.mock.timers.tick(2);
    const remainedPending = observedSignal?.aborted === false;
    release(new Response(JSON.stringify(body), { status: 200 }));
    const settled = await outcome;

    assert.equal(remainedPending, true, "host request remains live past the 2ms generic deadline");
    assert.equal(settled.error, undefined);
    assert.equal(requestCount, 1);
  };

  await exercise(client => client.readiness(), {
    project_root: "/tmp/project",
    provider: null,
    overall_status: "ready",
    checks: [],
    setup_actions: [],
  });
  await exercise(client => client.capabilities(), []);
});

test("BackendClient gives a provider switch and a setup action the long deadline", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const exercise = async (
    invoke: (client: BackendClient) => Promise<unknown>,
    body: unknown,
  ): Promise<void> => {
    let release = (_response: Response): void => undefined;
    let observedSignal: AbortSignal | undefined;
    const client = new BackendClient("http://openphysics.test", {
      timeoutMs: 2,
      fetchImpl: async (_input, init) => {
        observedSignal = init?.signal as AbortSignal | undefined;
        return new Promise<Response>((resolve, reject) => {
          release = resolve;
          observedSignal?.addEventListener("abort", () => {
            reject(new DOMException("aborted", "AbortError"));
          }, { once: true });
        });
      },
    });

    const outcome = invoke(client).then(
      value => ({ value, error: undefined }),
      error => ({ value: undefined, error }),
    );
    t.mock.timers.tick(2);
    const remainedPending = observedSignal?.aborted === false;
    release(new Response(JSON.stringify(body), { status: 200 }));
    const settled = await outcome;

    assert.equal(remainedPending, true, "the request remains live past the 2ms generic deadline");
    assert.equal(settled.error, undefined);
    assert.deepEqual(settled.value, body);
  };

  await exercise(client => client.updateProvider("codex"), {
    provider: "codex",
    provider_setup: { results: [], error: null },
  });
  await exercise(client => client.runProviderSetupAction("codex.fix_mcp_routing"), {
    action_id: "fix_mcp_routing",
    message: "Registered the hooks.",
    changed_files: [],
    metadata: {},
  });
});

test("BackendClient's switch and setup action wait out the long deadline and no more", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const exercise = async (invoke: (client: BackendClient) => Promise<unknown>): Promise<void> => {
    let observedSignal: AbortSignal | undefined;
    const client = new BackendClient("http://openphysics.test", {
      fetchImpl: async (_input, init) => {
        observedSignal = init?.signal as AbortSignal | undefined;
        return new Promise<Response>((_resolve, reject) => {
          observedSignal?.addEventListener("abort", () => {
            reject(new DOMException("aborted", "AbortError"));
          }, { once: true });
        });
      },
    });
    const outcome = invoke(client).then(() => undefined, (error) => error);
    await new Promise((resolve) => setImmediate(resolve));
    t.mock.timers.tick(5_000);
    assert.equal(observedSignal?.aborted, false, "live past the client's 5 s default");
    t.mock.timers.tick(54_999);
    assert.equal(observedSignal?.aborted, false, "live until the 60 s deadline");
    t.mock.timers.tick(1);
    assert.equal(observedSignal?.aborted, true, "aborted at the 60 s deadline");
    assert.ok(await outcome, "the call fails once its deadline has passed");
  };

  await exercise(client => client.updateProvider("codex"));
  await exercise(client => client.runProviderSetupAction("codex.fix_mcp_routing"));
});

test("BackendClient surfaces JSON error details", async () => {
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async () => new Response(JSON.stringify({
      detail: "OpenPhysics project not initialized"
    }), { status: 409 })
  });

  await assert.rejects(
    () => client.graph(),
    (error: unknown) => {
      assert.ok(error instanceof BackendHttpError);
      assert.equal(error.status, 409);
      assert.equal(error.detail, "OpenPhysics project not initialized");
      return true;
    }
  );
});

test("BackendClient propagates connection failures", async () => {
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async () => {
      throw new Error("connection refused");
    }
  });

  await assert.rejects(() => client.health(), /connection refused/);
});

test("BackendClient exposes a stable opaque connection generation", () => {
  const token = "credential-that-must-not-escape";
  const first = new BackendClient("http://openphysics.test///", { token });
  const second = new BackendClient("http://openphysics.test", { token });
  const expected = createHash("sha256")
    .update("http://openphysics.test\u0000credential-that-must-not-escape", "utf8")
    .digest("hex");

  assert.equal(first.connectionGeneration, expected);
  assert.equal(second.connectionGeneration, expected);
  assert.match(first.connectionGeneration, /^[a-f0-9]{64}$/);
  assert.equal(first.connectionGeneration.includes(token), false);
});

test("BackendClient refreshes rotated daemon credentials and retries once", async () => {
  const calls: Array<{ url: string; authorization?: string }> = [];
  let refreshes = 0;
  const client = new BackendClient("http://127.0.0.1:1001", {
    token: "old-token",
    refreshConnection: async () => {
      refreshes += 1;
      return { baseUrl: "http://127.0.0.1:2002", token: "new-token" };
    },
    fetchImpl: async (url, init) => {
      const headers = new Headers(init?.headers);
      calls.push({
        url: String(url),
        authorization: headers.get("authorization") ?? undefined,
      });
      if (calls.length === 1) {
        return new Response(JSON.stringify({ detail: "stale token" }), { status: 401 });
      }
      return new Response(JSON.stringify({ nodes: [], edges: [] }), { status: 200 });
    },
  });
  const beforeRefresh = client.connectionGeneration;

  await client.graph();

  assert.equal(refreshes, 1);
  assert.deepEqual(calls, [
    { url: "http://127.0.0.1:1001/graph", authorization: "Bearer old-token" },
    { url: "http://127.0.0.1:2002/graph", authorization: "Bearer new-token" },
  ]);
  assert.equal(client.url, "http://127.0.0.1:2002");
  assert.notEqual(client.connectionGeneration, beforeRefresh);
  assert.equal(
    client.connectionGeneration,
    createHash("sha256").update("http://127.0.0.1:2002\u0000new-token", "utf8").digest("hex"),
  );
});

test("BackendClient shares one credential refresh across concurrent 401 responses", async () => {
  let refreshes = 0;
  let oldTokenRequests = 0;
  let releaseOldTokenRequests!: () => void;
  const bothOldTokenRequestsArrived = new Promise<void>((resolve) => {
    releaseOldTokenRequests = resolve;
  });
  const authorizations: Array<string | null> = [];
  const client = new BackendClient("http://openphysics.test", {
    token: "old",
    refreshConnection: async () => {
      refreshes += 1;
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
      return { baseUrl: "http://openphysics.test", token: "new" };
    },
    fetchImpl: async (_url, init) => {
      const authorization = new Headers(init?.headers).get("authorization");
      authorizations.push(authorization);
      if (authorization === "Bearer old") {
        oldTokenRequests += 1;
        if (oldTokenRequests === 2) {
          releaseOldTokenRequests();
        }
        await bothOldTokenRequestsArrived;
        return new Response(JSON.stringify({ detail: "stale token" }), { status: 401 });
      }
      return new Response(JSON.stringify({ nodes: [], edges: [] }), { status: 200 });
    },
  });

  await Promise.all([client.graph(), client.graph()]);

  assert.equal(refreshes, 1);
  assert.deepEqual(authorizations.sort(), [
    "Bearer new",
    "Bearer new",
    "Bearer old",
    "Bearer old",
  ]);
});

test("BackendClient retries only once when refreshed credentials are rejected", async () => {
  let requests = 0;
  let refreshes = 0;
  const client = new BackendClient("http://openphysics.test", {
    token: "old",
    refreshConnection: async () => {
      refreshes += 1;
      return { baseUrl: "http://openphysics.test", token: "also-wrong" };
    },
    fetchImpl: async () => {
      requests += 1;
      return new Response(JSON.stringify({ detail: "unauthorized" }), { status: 401 });
    },
  });

  await assert.rejects(() => client.graph(), (error: unknown) => {
    assert.ok(error instanceof BackendHttpError);
    assert.equal(error.status, 401);
    return true;
  });
  assert.equal(refreshes, 1);
  assert.equal(requests, 2);
});

test("BackendClient refreshes credentials before opening a rejected SSE stream", async () => {
  const authorizations: Array<string | null> = [];
  const events: Array<{ event: string; data: unknown }> = [];
  const client = new BackendClient("http://openphysics.test", {
    token: "old",
    refreshConnection: async () => ({
      baseUrl: "http://openphysics.test",
      token: "new",
    }),
    fetchImpl: async (_url, init) => {
      authorizations.push(new Headers(init?.headers).get("authorization"));
      if (authorizations.length === 1) {
        return new Response("unauthorized", { status: 401 });
      }
      return new Response("event: targets_changed\ndata: {\"revision\":2}\n\n", {
        status: 200,
        headers: { "content-type": "text/event-stream" },
      });
    },
  });

  await client.streamEvents(
    (event, data) => events.push({ event, data }),
    new AbortController().signal,
  );

  assert.deepEqual(authorizations, ["Bearer old", "Bearer new"]);
  assert.deepEqual(events, [{ event: "targets_changed", data: { revision: 2 } }]);
});

test("BackendClient wraps node, layout, session, and blame endpoints", async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
  });

  await client.node("A_NODE");
  await client.saveLayout([{ label: "A_NODE", x: 1, y: 2 }]);
  await client.annotateNode("A_NODE", "note");
  await client.renameNode("A_NODE", "B_NODE");
  await client.lockNode("A_NODE");
  await client.sessions();
  await client.blame("A_NODE");

  assert.deepEqual(calls.map(call => [call.init?.method ?? "GET", new URL(call.url).pathname]), [
    ["GET", "/node/A_NODE"],
    ["POST", "/layout"],
    ["POST", "/node/A_NODE/annotate"],
    ["POST", "/node/A_NODE/rename"],
    ["POST", "/node/A_NODE/lock"],
    ["GET", "/sessions"],
    ["GET", "/blame/A_NODE"]
  ]);
  assert.deepEqual(JSON.parse(String(calls[3].init?.body)), { new_label: "B_NODE" });
});

test("the node tags edit posts its two lists to the encoded label", async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ node: { label: "A NODE/1" }, operation: "update" }), { status: 200 });
    }
  });

  await client.editNodeTags("A NODE/1", { add: ["alpha", "beta"] });
  await client.editNodeTags("A NODE/1", { remove: ["alpha"] });

  assert.deepEqual(
    calls.map((call) => [call.init?.method, new URL(call.url).pathname]),
    [
      ["POST", "/node/A%20NODE%2F1/tags"],
      ["POST", "/node/A%20NODE%2F1/tags"],
    ],
  );
  assert.deepEqual(
    calls.map((call) => JSON.parse(String(call.init?.body))),
    [{ add: ["alpha", "beta"] }, { remove: ["alpha"] }],
  );
});

test("the node delete's dry run and delete post booleans to the encoded label", async () => {
  // The route reads its flags as booleans and refuses anything else, so the
  // client sends nothing but true or false.
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
  });

  await client.previewNodeDelete("A NODE/1");
  await client.deleteNode("A NODE/1", true);
  await client.deleteNode("A NODE/1", false);

  assert.deepEqual(
    calls.map((call) => [call.init?.method, new URL(call.url).pathname]),
    [
      ["POST", "/node/A%20NODE%2F1/delete"],
      ["POST", "/node/A%20NODE%2F1/delete"],
      ["POST", "/node/A%20NODE%2F1/delete"],
    ],
  );
  assert.deepEqual(
    calls.map((call) => JSON.parse(String(call.init?.body))),
    [{ dry_run: true }, { repair: true }, { repair: false }],
  );
});

test("updateNode declares the write as an update of an existing node", async () => {
  // The daemon refuses a label that already stands unless the body carries
  // `may_update`. Every caller of this method is the node inspector saving a
  // field of a node the user has open, so the flag is not a decision to leave
  // to the call site — without it the inspector could not save at all.
  const bodies: unknown[] = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (_url, init) => {
      bodies.push(JSON.parse(String(init?.body)));
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
  });

  await client.updateNode("HORIZON_AREA", { content: "the corrected statement" });
  await client.updateNode("HORIZON_AREA", { content: "again", override_review: true });

  assert.deepEqual(bodies, [
    { label: "HORIZON_AREA", content: "the corrected statement", may_update: true },
    { label: "HORIZON_AREA", content: "again", override_review: true, may_update: true },
  ]);
});

test("draft text amendments send only the selected field and expected text", async () => {
  const calls: Array<{ path: string; method: string | undefined; body: unknown }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ path: new URL(String(url)).pathname, method: init?.method, body: JSON.parse(String(init?.body)) });
      return new Response(JSON.stringify({ field: "content", value: "new", detail: { draft_handle: "draft:D/ONE" } }));
    },
  });
  const result = await client.updateDraftText("draft:D/ONE", { field: "content", value: "new", expected_value: "" });
  await client.updateDraftText("draft:D/ONE", { field: "description", value: "overwrite" });
  assert.deepEqual(calls, [
    { path: "/draft/draft%3AD%2FONE/text", method: "POST", body: { field: "content", value: "new", expected_value: "" } },
    { path: "/draft/draft%3AD%2FONE/text", method: "POST", body: { field: "description", value: "overwrite" } },
  ]);
  assert.equal(result.value, "new");
  assert.equal(result.detail.draft_handle, "draft:D/ONE");
});

test("BackendClient wraps settings, project-guidance, and skills endpoints", async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
  });

  await client.composeSkills();
  await client.updateProvider("claude_code");
  await client.projectGuidance();
  await client.updateProjectGuidance({ entries: [{ id: "g1", enabled: false }], delete: ["g2"] });
  const fixtureRoot = "/tmp/fixture";
  await client.skillSourceBlocks(fixtureRoot);
  await client.skillSourceBlock("role.deriver", fixtureRoot);
  await client.skillStateSubscriptions(fixtureRoot);
  await client.skillBlockReferences("state_subscription.target_state", fixtureRoot);
  await client.skillDiagnostics();
  await client.skillArtifactPreview("manifest-1", "codex.skill.main");

  assert.deepEqual(calls.map(call => [call.init?.method ?? "GET", new URL(call.url).pathname]), [
    ["POST", "/skills/compose"],
    ["POST", "/settings/provider"],
    ["GET", "/project-guidance"],
    ["POST", "/project-guidance"],
    ["GET", "/skills/source-blocks"],
    ["GET", "/skills/source-block/role.deriver"],
    ["GET", "/skills/state-subscriptions"],
    ["GET", "/skills/references/state_subscription.target_state"],
    ["GET", "/skills/diagnostics"],
    ["GET", "/skills/artifact-preview"]
  ]);
  assert.equal(new URL(calls.at(-1)!.url).searchParams.get("manifest_id"), "manifest-1");
  assert.equal(new URL(calls.at(-1)!.url).searchParams.get("target_id"), "codex.skill.main");
  for (const index of [4, 5, 6, 7]) {
    assert.equal(new URL(calls[index].url).searchParams.get("project_root"), fixtureRoot);
  }
  assert.deepEqual(JSON.parse(String(calls[3].init?.body)), { entries: [{ id: "g1", enabled: false }], delete: ["g2"] });
});

test("a resolve of staged settings sends the named paths", async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
  });

  await client.resolvePendingConfigEdit(true, "token-1", ["workflow.max_rounds", "staff"]);
  await client.resolvePendingConfigEdit(false, null, ["workflow.full_auto"]);

  assert.deepEqual(
    calls.map((call) => [call.init?.method, new URL(call.url).pathname]),
    [
      ["POST", "/settings/pending-edit"],
      ["POST", "/settings/pending-edit"],
    ],
  );
  assert.deepEqual(
    calls.map((call) => JSON.parse(String(call.init?.body))),
    [
      { accept: true, edit_token: "token-1", paths: ["workflow.max_rounds", "staff"] },
      { accept: false, paths: ["workflow.full_auto"] },
    ],
  );
});

test("BackendClient wraps skill substitutions endpoint", async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify([]), { status: 200 });
    }
  });

  await client.skillSubstitutions();

  assert.deepEqual(calls.map(call => [call.init?.method ?? "GET", new URL(call.url).pathname]), [
    ["GET", "/skills/substitutions"],
  ]);
});

test("BackendClient skill diagnostics omits or encodes the project_root query", async () => {
  const urls: string[] = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async url => {
      urls.push(String(url));
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    },
  });

  await client.skillDiagnostics();
  await client.skillDiagnostics("/tmp/authoring fixture?one=two");

  assert.equal(urls[0], "http://openphysics.test/skills/diagnostics");
  assert.equal(
    urls[1],
    "http://openphysics.test/skills/diagnostics?project_root=%2Ftmp%2Fauthoring%20fixture%3Fone%3Dtwo",
  );
});

test("BackendClient gives skill diagnostics the long-request timeout override", async () => {
  let observedSignal: AbortSignal | undefined;
  const client = new BackendClient("http://openphysics.test", {
    timeoutMs: 1,
    fetchImpl: async (_url, init) => {
      observedSignal = init?.signal as AbortSignal | undefined;
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(resolve, 15);
        observedSignal?.addEventListener("abort", () => {
          clearTimeout(timer);
          reject(new Error("constructor timeout was used"));
        }, { once: true });
      });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    },
  });

  await client.skillDiagnostics();

  assert.equal(observedSignal?.aborted, false);
});

test("Finish Setup uses the initialization transport backstop", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let signal: AbortSignal | undefined;
  let respond!: (response: Response) => void;
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (_url, init) => {
      signal = init?.signal ?? undefined;
      return new Promise<Response>((resolve) => { respond = resolve; });
    },
  });

  const response = client.commitWizardStep2({});
  try {
    assert.ok(signal);
    t.mock.timers.tick(599_999);
    assert.equal(signal.aborted, false);
    t.mock.timers.tick(1);
    assert.equal(signal.aborted, true);
  } finally {
    respond(Response.json({ ok: true }));
    await response;
  }
});

test("BackendClient gives the 401 retry a fresh timeout budget, not the first attempt's residue", async () => {
  // The daemon-restart case the token-rotation retry exists for: the 401 arrives
  // only after most of the per-request budget is spent. Sharing one deadline
  // across both attempts aborts the retry. The retry must get the whole budget
  // again.
  //
  // Driven through a *default-budget* endpoint deliberately. A call that
  // overrides timeoutMs (the 60s LONG_REQUEST_TIMEOUT_MS family) makes the
  // constructor's value dead, so a fake burning 0.8 × 60 ms could never outrun
  // the real 60 000 ms deadline and both assertions would hold vacuously —
  // under the shared-controller shape too.
  const timeoutMs = 60;
  const attempts: Array<{ authorization: string | null; aborted: boolean }> = [];
  const client = new BackendClient("http://openphysics.test", {
    timeoutMs,
    token: "old",
    refreshConnection: async () => ({ baseUrl: "http://openphysics.test", token: "new" }),
    fetchImpl: async (_url, init) => {
      const authorization = new Headers(init?.headers).get("authorization");
      const signal = init?.signal as AbortSignal | undefined;
      // Burn most of this attempt's budget before answering.
      await new Promise<void>((resolve) => setTimeout(resolve, timeoutMs * 0.8));
      attempts.push({ authorization, aborted: Boolean(signal?.aborted) });
      if (signal?.aborted) {
        throw new DOMException("aborted", "AbortError");
      }
      if (authorization === "Bearer old") {
        return new Response(JSON.stringify({ detail: "stale token" }), { status: 401 });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    },
  });

  await client.settings();

  assert.deepEqual(
    attempts,
    [
      { authorization: "Bearer old", aborted: false },
      { authorization: "Bearer new", aborted: false },
    ],
    "the retry ran under its own deadline rather than the first attempt's residue"
  );
});

test("BackendClient still aborts a single attempt that outruns its own timeout", async () => {
  // The per-attempt controller must not weaken the deadline itself.
  const client = new BackendClient("http://openphysics.test", {
    timeoutMs: 20,
    fetchImpl: (_url, init) =>
      new Promise<Response>((_resolve, reject) => {
        (init?.signal as AbortSignal | undefined)?.addEventListener("abort", () =>
          reject(new DOMException("aborted", "AbortError"))
        );
      }),
  });

  await assert.rejects(() => client.health(), /abort/i);
});

test("a clearing sends the displayed token even when empty, and keeps the older request shape", async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ node: { label: "A NODE" } }), { status: 200 });
    }
  });

  await client.unflagNode("A NODE");
  await client.unflagNode("A NODE", "the sign is fixed in (3)");
  await client.unflagNode("A NODE", undefined, "painted");
  await client.unflagNode("A NODE", undefined, "");

  assert.deepEqual(
    calls.map((call) => [call.init?.method, new URL(call.url).pathname]),
    [
      ["POST", "/node/A%20NODE/unflag"],
      ["POST", "/node/A%20NODE/unflag"],
      ["POST", "/node/A%20NODE/unflag"],
      ["POST", "/node/A%20NODE/unflag"],
    ],
  );
  assert.equal(calls[0].init?.body, undefined);
  assert.equal(new Headers(calls[0].init?.headers).get("content-type"), null);
  assert.deepEqual(JSON.parse(String(calls[1].init?.body)), { reason: "the sign is fixed in (3)" });
  assert.deepEqual(JSON.parse(String(calls[2].init?.body)), { flag_token: "painted" });
  assert.deepEqual(JSON.parse(String(calls[3].init?.body)), { flag_token: "" });
});

test("shutdown uses only the selected credentials when the endpoint returns 401", async () => {
  let requests = 0;
  let refreshes = 0;
  const client = new BackendClient("http://127.0.0.1:38765", {
    token: "fixture",
    fetchImpl: async () => { requests++; return Response.json({}, { status: 401 }); },
    refreshConnection: async () => { refreshes++; return { baseUrl: "http://127.0.0.1:38766" }; },
  });
  await assert.rejects(client.shutdownDaemon());
  assert.equal(refreshes, 0);
  assert.equal(requests, 1);
});
