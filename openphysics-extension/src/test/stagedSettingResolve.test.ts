import { recorded, resetVscodeMock, responses } from "./vscodeMock";
import test from "node:test";
import assert from "node:assert/strict";
import { resolveStagedSettings } from "../panels/stagedSettingResolve";

const unrelatedSettingReads = {
  settings: async () => assert.fail("workflow shouldn't be read"),
  getPendingConfigEdit: async () => assert.fail("the proposal shouldn't be read"),
};

test("a missing client reports no-client", async () => {
  assert.deepEqual(await resolveStagedSettings(async () => undefined, true, "token", ["conventions"]), {
    kind: "not-sent", reason: "no-client",
  });
});

test("malformed keys report bad-keys without calling the client", async () => {
  const client = {
    ...unrelatedSettingReads,
    resolvePendingConfigEdit: async () => assert.fail("resolve should not have been sent"),
  };
  for (const keys of [undefined, null, "conventions", {}, [], ["conventions", 3], new Array(1)]) {
    assert.deepEqual(await resolveStagedSettings(async () => client, true, "token", keys), {
      kind: "not-sent", reason: "bad-keys",
    });
  }
});

test("a missing or malformed token reports bad-token for either decision without calling the client", async () => {
  for (const accept of [true, false]) {
    for (const token of ["", null, undefined, 0, true, {}]) {
      assert.deepEqual(await resolveStagedSettings(
        async () => assert.fail("resolve should not ask for a client"), accept, token, ["conventions"],
      ), { kind: "not-sent", reason: "bad-token" });
    }
  }
});

test("a refusal carries the engine's errors", async () => {
  const client = {
    ...unrelatedSettingReads,
    resolvePendingConfigEdit: async () => ({ ok: false, errors: ["Edit changed.", "Read it again."] }),
  };
  assert.deepEqual(await resolveStagedSettings(async () => client, true, "token", ["conventions"]), {
    kind: "refused", errors: ["Edit changed.", "Read it again."],
  });
});

test("only ok true settles and a refusal only carries a list of strings", async () => {
  const cases: Array<[unknown, string[]]> = [
    [{}, []],
    [null, []],
    [{ ok: "true", errors: ["Changed."] }, ["Changed."]],
    [{ ok: 1, errors: "Changed." }, []],
    [{ ok: false, errors: ["Changed.", 1] }, []],
    [{ ok: false, errors: new Array(1) }, []],
  ];
  for (const [answer, errors] of cases) {
    const client = {
      ...unrelatedSettingReads,
      resolvePendingConfigEdit: async () => answer as Record<string, unknown>,
    };
    assert.deepEqual(await resolveStagedSettings(async () => client, true, "token", ["conventions"]), {
      kind: "refused", errors,
    });
  }
});

test("a thrown client acquisition or resolve carries the original exception", async () => {
  const error = new Error("offline");
  const fail = async () => { throw error; };
  for (const provider of [fail, async () => ({ ...unrelatedSettingReads, resolvePendingConfigEdit: fail })]) {
    assert.deepEqual(await resolveStagedSettings(provider, false, "token", ["conventions"]), {
      kind: "failed", error,
    });
  }
});

for (const accept of [true, false]) {
  test(`a settled ${accept ? "accept" : "reject"} carries the answer and sends the keys unchanged`, async () => {
    const keys = Object.freeze(['"research_question"', "__proto__", "conventions"]);
    const editToken = accept ? "accept-token" : "reject-token";
    const answer = { ok: true, settings: { conventions: ["first"] } };
    const client = {
      ...unrelatedSettingReads,
      resolvePendingConfigEdit: async (actualAccept: boolean, actualToken: string | null, actualKeys?: readonly string[]) => {
        assert.equal(actualAccept, accept);
        assert.equal(actualToken, editToken);
        assert.equal(actualKeys, keys);
        return answer;
      },
    };
    assert.deepEqual(await resolveStagedSettings(async () => client, accept, editToken, keys), {
      kind: "settled", answer,
    });
  });
}


test("declining a flag-clearing accept reports declined and does not resolve", async () => {
  resetVscodeMock();
  const key = "workflow.auto_flag_clearing";
  const client = {
    settings: async () => ({ workflow: { auto_flag_clearing: false } }),
    getPendingConfigEdit: async () => ({ pending_edit: { fields: { [key]: true }, edit_token: "token" } }),
    resolvePendingConfigEdit: async () => assert.fail("declining should prevent the write"),
  };
  assert.deepEqual(await resolveStagedSettings(async () => client, true, "token", [key]), {
    kind: "not-sent", reason: "declined",
  });
  assert.equal(recorded.showWarningMessage[0][0], "Allow agents to clear flags?");
});

test("rejecting flag clearing reads no proposal and asks no question", async () => {
  resetVscodeMock();
  const answer = { ok: true };
  const client = {
    ...unrelatedSettingReads,
    resolvePendingConfigEdit: async () => answer,
  };
  assert.deepEqual(await resolveStagedSettings(async () => client, false, "token", ["workflow.full_auto"]), {
    kind: "settled", answer,
  });
  assert.deepEqual(recorded.showWarningMessage, []);
});

test("an unreadable pending edit guards each named flag-clearing switch", async () => {
  resetVscodeMock();
  const keys = ["workflow.auto_flag_clearing", "workflow.full_auto"];
  const client = {
    settings: async () => ({ workflow: {} }),
    getPendingConfigEdit: async () => { throw new Error("read failed"); },
    resolvePendingConfigEdit: async () => assert.fail("declining either switch should prevent the write"),
  };
  responses.showWarningMessage.push("Enable and sweep", undefined);
  assert.deepEqual(await resolveStagedSettings(async () => client, true, "token", keys), {
    kind: "not-sent", reason: "declined",
  });
  assert.deepEqual(recorded.showWarningMessage.map(args => args[0]), [
    "Allow agents to clear flags?", "Turn on full-auto?",
  ]);
});

const LEAF_QUESTION = "Allow agents to clear flags?";
const FULL_AUTO_QUESTION = "Turn on full-auto?";
const stagedWriteCases: Array<{
  label: string;
  key: string;
  value: unknown;
  questions: string[];
  readFails?: boolean;
  decline?: boolean;
}> = [
  { label: "a workflow group enabling Full auto", key: "workflow", value: { full_auto: true }, questions: [FULL_AUTO_QUESTION] },
  { label: "a workflow group enabling clearing", key: "workflow", value: { auto_flag_clearing: true }, questions: [LEAF_QUESTION] },
  {
    label: "a workflow group enabling both switches",
    key: "workflow",
    value: { full_auto: true, auto_flag_clearing: true },
    questions: [LEAF_QUESTION, FULL_AUTO_QUESTION],
  },
  {
    label: "a workflow group naming neither switch",
    key: "workflow",
    value: { max_rounds: 6 },
    questions: [],
  },
  { label: "a doubled-dot switch", key: "workflow..auto_flag_clearing", value: true, questions: [LEAF_QUESTION] },
  {
    label: "an escaped workflow key and normalized mapping key",
    key: '".workflow."',
    value: { ".full_auto.": true },
    questions: [FULL_AUTO_QUESTION],
  },
  {
    label: "a workflow alias overwritten by a later mapping key",
    key: "workflow",
    value: { ".full_auto.": true, full_auto: false },
    questions: [],
  },
  {
    label: "whitespace in a path segment",
    key: "workflow. full_auto",
    value: true,
    questions: [],
  },
  {
    label: "an unreadable workflow group",
    key: "workflow",
    value: undefined,
    questions: [LEAF_QUESTION, FULL_AUTO_QUESTION],
    readFails: true,
  },
  {
    label: "a declined workflow group",
    key: "workflow",
    value: { auto_flag_clearing: true, full_auto: true },
    questions: [LEAF_QUESTION, FULL_AUTO_QUESTION],
    decline: true,
  },
];

for (const { label, key, value, questions, readFails, decline } of stagedWriteCases) {
  test(`staged flag-clearing accept checks ${label}`, async t => {
    resetVscodeMock();
    responses.showWarningMessage.push(...questions.map((_, index) =>
      decline && index === questions.length - 1 ? undefined : "Enable and sweep",
    ));
    const answer = { ok: true };
    const write = t.mock.fn(async (_accept: boolean, _token: string, _keys: readonly string[]) => {
      assert.deepEqual(recorded.showWarningMessage.map(args => args[0]), questions);
      return answer;
    });
    const client = {
      settings: async () => ({ workflow: {} }),
      getPendingConfigEdit: async () => {
        if (readFails) throw new Error("read failed");
        return { pending_edit: { fields: { [key]: value }, edit_token: "token" } };
      },
      resolvePendingConfigEdit: write,
    };
    assert.deepEqual(await resolveStagedSettings(async () => client, true, "token", [key]), decline
      ? { kind: "not-sent", reason: "declined" }
      : { kind: "settled", answer });
    assert.deepEqual(recorded.showWarningMessage.map(args => args[0]), questions);
    assert.deepEqual(write.mock.calls.map(call => call.arguments), decline ? [] : [[true, "token", [key]]]);
  });
}
