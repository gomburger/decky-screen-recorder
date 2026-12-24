// Steam's menu does not blur the game behind it while a KMS recording runs
// (holdMenuBlur in src/steam-internals.ts, told by src/watch.ts).

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
globalThis.SP_REACT = { createElement: (...parts) => parts };

// As Steam's own: what its menu asks for goes through the same method.
class GamescopeStore {
    m_bForceSuppressBlur = false;
    SetForceSuppressBlur(suppress) { this.m_bForceSuppressBlur = suppress; }
}
let store;
globalThis.DFL = { findVar: (filter) => [null, 1, {}, store].find(filter) };

const { holdMenuBlur } = await import("../../src/steam-internals.ts");
const watch = await import("../../src/watch.ts");

// As watch_state() in main.py sends it.
const tell = (status, method, compare_step = "") => watch.stateTold({
    status, compare_step, method, finished: 0, error: "", error_count: 0, last_file: "" });

beforeEach(() => {
    tell("idle", "kms");
    watch.stopWatching();
    store = new GamescopeStore();
});

test("held from a KMS recording's start to its stop", () => {
    tell("starting", "kms");
    assert.equal(store.m_bForceSuppressBlur, true);
    tell("recording", "kms");
    assert.equal(store.m_bForceSuppressBlur, true);
    tell("saving", "kms");
    assert.equal(store.m_bForceSuppressBlur, false);
    assert.equal(Object.hasOwn(store, "SetForceSuppressBlur"), false);
});

test("an answer, which has the method among its prefs, keeps it held", async () => {
    tell("starting", "kms");
    answers.get_state = async () => ({ status: "recording", compare_step: "", prefs: { method: "kms" },
        finished: 0, error: "", error_count: 0, last_file: "" });
    await watch.checkRecording();
    assert.equal(store.m_bForceSuppressBlur, true);
});

test("PipeWire leaves Steam's menu alone, also within a comparison", () => {
    tell("recording", "pw");
    assert.equal(store.m_bForceSuppressBlur, false);
    tell("recording", "kms", "pw");
    assert.equal(store.m_bForceSuppressBlur, false);
    tell("recording", "pw", "kms");
    assert.equal(store.m_bForceSuppressBlur, true);
});

test("held while the replay keeps what KMS captures, unless the screen is to be left as it is", () => {
    const kept = (replay, changes = {}) => {
        watch.stateTold({ status: "idle", compare_step: "", method: "kms", original_colors: "auto", replay, finished: 0, error: "", error_count: 0, last_file: "", ...changes });
        return store.m_bForceSuppressBlur;
    };
    assert.deepEqual(["starting", "on", "waiting", "on", "off"].map((state) => kept(state)), [true, true, false, true, false]);
    assert.equal(kept("on", { original_colors: "always" }), true);
    assert.equal(kept("on", { original_colors: "off" }), false);
    assert.equal(kept("on", { method: "pw" }), false);
    // An answer, with the choices among its prefs.
    assert.equal(kept({ state: "on" }, { method: undefined, original_colors: undefined, prefs: { method: "kms", original_colors: "auto" } }), true);
    assert.equal(kept({ state: "on" }, { method: undefined, original_colors: undefined, prefs: { method: "kms", original_colors: "off" } }), false);
    // A recording holds it whatever the choice.
    assert.equal(kept("paused", { status: "recording", original_colors: "off" }), true);
    watch.stopWatching();
});

test("what Steam asks for meanwhile is its own again afterwards", () => {
    holdMenuBlur(true);
    store.SetForceSuppressBlur(true);   // an external display connected
    assert.equal(store.m_bForceSuppressBlur, true);
    holdMenuBlur(false);
    assert.equal(store.m_bForceSuppressBlur, true);
    holdMenuBlur(true);
    store.SetForceSuppressBlur(false);  // and disconnected
    assert.equal(store.m_bForceSuppressBlur, true);
    holdMenuBlur(false);
    assert.equal(store.m_bForceSuppressBlur, false);
});

test("without the store, or a way to find it, nothing happens", () => {
    store = undefined;
    holdMenuBlur(true);
    holdMenuBlur(false);
    const { findVar } = DFL;
    delete DFL.findVar;
    holdMenuBlur(true);
    holdMenuBlur(false);
    DFL.findVar = findVar;
});
