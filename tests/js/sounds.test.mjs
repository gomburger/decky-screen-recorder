// Steam's recording sounds: the start on the press (src/panel.ts), the stop when the
// backend says a capture has ended (src/watch.ts).

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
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
const ALL = { start: true, stop: true, replay: true };
// As watch_state() in main.py sends it.
const tell = (status, ended, changes = {}) => watch.stateTold({ status, ended, sounds: ALL,
    method: "pw", finished: 0, error: "", error_count: 0, last_file: "", ...changes });

beforeEach(() => {
    loadRecordingSounds();
    tell("idle", 0);
    watch.stopWatching();
    played.length = toasts.length = 0;
});

afterEach(() => watch.stopWatching());  // or its timer keeps the tests from ending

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
    tell("recording", 2, { finished: 1, error_count: 1, sounds: { ...ALL, stop: false } });
    tell("idle", 3, { finished: 2, error_count: 1, sounds: { ...ALL, stop: false } });
    assert.equal(toasts[2].playSound, undefined);
});

test("none when it is off, or for what happened before the plugin looked", () => {
    tell("recording", 0, { sounds: { ...ALL, stop: false } });
    tell("saving", 1, { sounds: { ...ALL, stop: false } });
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

test("a clip of the replay sounds as it is asked for, and is told once saved, with no watch running", () => {
    const HIGHLIGHT = "https://steamloopback.host/sounds/recording_highlight.wav 0";
    const kept = (changes) => tell("idle", 0, { replay: "on", replay_requests: 0, replays_saved: 0, ...changes });
    kept();
    watch.stopWatching();
    kept({ replay_requests: 1, replay_saving: true });
    assert.deepEqual([played, toasts], [[HIGHLIGHT], []]);
    kept({ replay_requests: 1, replays_saved: 1, finished: 1, last_file: "/v/Recording_1_kms_replay.mp4" });
    assert.deepEqual([played.length, toasts], [1, [{ title: "Replay saved", body: "Recording_1_kms_replay.mp4", playSound: false }]]);
    // Its problems have their own title; the sound and the toast go by the settings.
    watch.stopWatching();
    const more = { replay_requests: 1, replays_saved: 1, finished: 1 };
    kept({ ...more, replay: "off", error: "replay_stopped", error_count: 1 });
    assert.deepEqual([toasts.length, toasts[1].title, toasts[1].playSound], [2, "Replay problem", undefined]);
    kept({ replay_requests: 2, replays_saved: 2, finished: 2, error_count: 1, sounds: { ...ALL, replay: false }, saved_toast: false });
    assert.deepEqual([played.length, toasts.length], [1, 2]);
    // Nothing has sounded, so the toast does.
    kept({ replay_requests: 3, replays_saved: 3, finished: 3, error_count: 1, sounds: { ...ALL, replay: false } });
    assert.deepEqual([played.length, toasts[2].playSound], [1, undefined]);
});

test("a clip saved elsewhere than chosen is told as saved, with where", () => {
    const kept = (changes) => tell("idle", 0, { replay: "on", replay_requests: 1, replays_saved: 0, ...changes });
    kept();
    watch.stopWatching();
    // Also with the notification off: it is not where it was to be.
    kept({ replays_saved: 1, finished: 1, last_file: "/v/a_replay.mp4", error: "replay_elsewhere", error_count: 1, saved_toast: false });
    assert.deepEqual(toasts.map(({ title, playSound }) => [title, playSound]), [["Replay saved", false]]);
    assert.match(toasts[0].body, /^Over 4 GB.*internal drive$/);
    // One that had waited for its drive.
    kept({ replays_saved: 1, finished: 2, error: "replay_elsewhere", error_count: 2 });
    assert.deepEqual([toasts.length, toasts[1].title, toasts[1].playSound], [2, "Replay saved", undefined]);
});
