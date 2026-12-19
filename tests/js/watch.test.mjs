// The toasts the watch raises as the backend's state changes (src/watch.ts).

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, toasts } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
globalThis.SP_REACT = { createElement: (...parts) => parts };
globalThis.DFL = {};

const watch = await import("../../src/watch.ts");
const { STRINGS } = await import("../../src/strings.ts");
const { pickLang } = await import("../../src/pure.ts");
const text = STRINGS[pickLang(navigator.language)];

const state = { status: "idle", finished: 0, error: "", error_count: 0, compare_step: "", last_file: "" };
const poll = (change) => {
    Object.assign(state, change);
    answers.get_state = async () => ({ ...state });
    return watch.checkRecording();
};

beforeEach(() => poll({ compare_step: "" }).then(() => { toasts.length = 0; }));

test("a saved recording and a failure each raise one toast", async () => {
    await poll({ finished: state.finished + 1, last_file: "/v/a.mp4" });
    await poll({});
    assert.deepEqual(toasts, [{ title: text["toast.saved"], body: "a.mp4" }]);
    toasts.length = 0;
    await poll({ error: "start_failed", error_count: state.error_count + 1 });
    await poll({});
    assert.deepEqual(toasts, [{ title: text["toast.failed"], body: text["err.start_failed"] }]);
});

test("a recording a sleep ended raises one toast, saved and why", async () => {
    await poll({ finished: state.finished + 1, last_file: "/v/a.mp4", error: "slept", error_count: state.error_count + 1 });
    await poll({});
    assert.deepEqual(toasts, [{ title: text["toast.saved"], body: text["err.slept"] }]);
});

test("a recording saved as asked goes untold with its toast off, but not a sleep's or a failure", async () => {
    await poll({ saved_toast: false, finished: state.finished + 1, last_file: "/v/a.mp4" });
    await poll({});
    assert.deepEqual(toasts, []);
    await poll({ finished: state.finished + 1, last_file: "/v/b.mp4", error: "slept", error_count: state.error_count + 1 });
    await poll({});
    assert.deepEqual(toasts, [{ title: text["toast.saved"], body: text["err.slept"] }]);
    toasts.length = 0;
    await poll({ error: "start_failed", error_count: state.error_count + 1 });
    await poll({ saved_toast: true });
    assert.deepEqual(toasts, [{ title: text["toast.failed"], body: text["err.start_failed"] }]);
});

test("a comparison's recordings become one toast at its end", async () => {
    await poll({ status: "recording", compare_step: "kms", error: "" });
    await poll({ finished: state.finished + 1, compare_step: "pw" });
    assert.deepEqual(toasts, []);
    await poll({ status: "idle", finished: state.finished + 1, compare_step: "" });
    await poll({});
    assert.deepEqual(toasts, [{ title: text["toast.compared"], body: text["toast.compared.body"].replace("{count}", "2") }]);
});

test("a comparison with a failed step raises only the failure", async () => {
    await poll({ status: "recording", compare_step: "kms", error: "" });
    await poll({ compare_step: "pw", error: "start_failed", error_count: state.error_count + 1 });
    await poll({ status: "idle", finished: state.finished + 1, compare_step: "" });
    assert.deepEqual(toasts, [{ title: text["toast.failed"], body: text["err.start_failed"] }]);
});
