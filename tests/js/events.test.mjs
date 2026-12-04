// State events beside the watch's asking (src/watch.ts, src/backend.ts): no toast
// lost or raised twice, and asking less only where events can be counted on.

import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, asked, listeners, toasts, withoutEvents } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
globalThis.SP_REACT = { createElement: (...parts) => parts };
globalThis.DFL = {};

const watch = await import("../../src/watch.ts");
const { listenState } = await import("../../src/backend.ts");
const { STRINGS } = await import("../../src/strings.ts");
const { pickLang } = await import("../../src/pure.ts");
const text = STRINGS[pickLang(navigator.language)];

let seq = 0;
let events = true;
const state = { status: "idle", capturing: false, finished: 0, last_file: "", error: "", error_count: 0, compare_step: "" };
// The backend changes; the snapshot is what it would send or answer now.
const change = (next) => ({ ...Object.assign(state, next), seq: ++seq, events });
const answer = (snapshot) => { answers.get_state = async () => snapshot ?? change({}); };
const settle = () => new Promise((resolve) => setImmediate(resolve));
const tell = (next) => watch.stateTold(change(next));
const polls = () => asked.filter((name) => name === "get_state").length;
const saved = (name) => ({ finished: state.finished + 1, last_file: `/v/${name}`, status: "idle", capturing: false });
const pass = async (ms) => {
    for (let passed = 0; passed < ms; passed += 1000) {
        mock.timers.tick(1000);
        await settle();
    }
};

beforeEach(async () => {
    mock.timers.enable({ apis: ["setInterval", "Date"], now: 1000 });
    events = true;
    change({ status: "idle", compare_step: "", error: "" });
    answer();
    watch.stopWatching();
    await watch.checkRecording();
    toasts.length = 0;
    asked.length = 0;
});
afterEach(() => {
    watch.stopWatching();
    mock.timers.reset();
});

test("a save told by event raises one toast, also when asked again", async () => {
    tell({ status: "recording", capturing: true });
    tell(saved("a.mp4"));
    assert.deepEqual(toasts, [{ title: text["toast.saved"], body: "a.mp4" }]);
    await pass(30000);
    assert.equal(toasts.length, 1);
});

test("a lost event is made up for within 5 s", async () => {
    tell({ status: "recording", capturing: true });
    change(saved("b.mp4"));  // never told
    await pass(4000);
    assert.deepEqual(toasts, []);
    await pass(1000);
    assert.deepEqual(toasts, [{ title: text["toast.saved"], body: "b.mp4" }]);
});

test("an answer older than an event is dropped", async () => {
    tell({ status: "recording", capturing: true });
    const old = change({});
    tell(saved("c.mp4"));
    answer(old);
    await watch.checkRecording();
    answer();
    await watch.checkRecording();
    assert.equal(toasts.length, 1);
});

test("a comparison told by events becomes one toast", async () => {
    tell({ compare_step: "pw" });
    tell({ status: "recording" });
    tell(saved("d.mp4"));
    tell({ compare_step: "kms" });
    tell({ status: "recording" });
    tell(saved("e.mp4"));
    assert.deepEqual(toasts, []);
    tell({ compare_step: "" });
    await pass(20000);
    assert.deepEqual(toasts, [{ title: text["toast.compared"], body: text["toast.compared.body"].replace("{count}", "2") }]);
});

test("outside a watch an idle failure raises nothing, as before", async () => {
    tell({ error: "output_invalid", error_count: state.error_count + 1 });
    assert.deepEqual(toasts, []);
});

test("asks every 5 s with events and stops after the work ends", async () => {
    tell({ status: "recording", capturing: true });
    await pass(20000);
    assert.equal(polls(), 4);
    tell(saved("f.mp4"));
    await pass(60000);
    assert.equal(polls(), 6);
});

for (const [name, setUp] of [
    ["the backend sends none", () => { events = false; return () => {}; }],
    ["Decky has none", () => withoutEvents()],
]) {
    test(`asks every 2 s where ${name}`, async () => {
        const undo = setUp();
        answer();
        await watch.checkRecording();
        change({ status: "recording" });
        asked.length = 0;
        watch.watchRecording();
        await pass(20000);
        undo();
        assert.equal(polls(), 10);
    });
}

test("listening ends when asked to", () => {
    const stop = listenState(() => {});
    assert.equal(listeners.size, 1);
    stop();
    assert.equal(listeners.size, 0);
});
