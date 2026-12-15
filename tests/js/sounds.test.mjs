// Steam's recording sounds: the start on the press (src/panel.ts), the stop when the
// backend says a capture has ended (src/watch.ts).

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { toasts } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
globalThis.SP_REACT = { createElement: (...parts) => parts };

const played = [];
globalThis.Audio = class {
    constructor(url) { this.url = url; }
    play() { played.push(`${this.url} ${this.currentTime}`); return Promise.reject(new Error("no such file")); }
};

const { loadRecordingSounds, playRecordingSound } = await import("../../src/steam-internals.ts");
const watch = await import("../../src/watch.ts");

const STOP = "https://steamloopback.host/sounds/recording_stop.wav 0";
// As watch_state() in main.py sends it.
const tell = (status, ended, changes = {}) => watch.stateTold({ status, ended, sounds: true, compare_step: "",
    method: "pw", finished: 0, error: "", error_count: 0, last_file: "", ...changes });

beforeEach(() => {
    loadRecordingSounds();
    tell("idle", 0);
    watch.stopWatching();
    played.length = toasts.length = 0;
});

test("the stop sound plays once, when the capture has ended", () => {
    tell("starting", 0);
    tell("recording", 0);
    tell("saving", 0);
    assert.deepEqual(played, []);
    tell("saving", 1);
    tell("idle", 1);
    assert.deepEqual(played, [STOP]);
});

test("the saved toast is silent after the stop sound, and a failure is not", () => {
    tell("recording", 0);
    tell("idle", 1, { finished: 1, last_file: "/x/a.mp4" });
    assert.equal(toasts[0].playSound, false);
    tell("recording", 1, { finished: 1 });
    tell("idle", 2, { finished: 1, error: "save_failed", error_count: 1 });
    assert.equal(toasts[1].playSound, undefined);
    tell("recording", 2, { finished: 1, error_count: 1, sounds: false });
    tell("idle", 3, { finished: 2, error_count: 1, sounds: false });
    assert.equal(toasts[2].playSound, undefined);
});

test("none when it is off, or for what happened before the plugin looked", () => {
    tell("recording", 0, { sounds: false });
    tell("saving", 1, { sounds: false });
    tell("idle", 1);
    watch.stopWatching();
    tell("idle", 2);
    assert.deepEqual(played, []);
});

test("a sound that cannot play is no error", async () => {
    playRecordingSound("start");
    await new Promise((done) => setTimeout(done));
    assert.deepEqual(played, ["https://steamloopback.host/sounds/recording_start.wav 0"]);
});
