// The log view: what it says of what the backend read in the log files.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import "./support/src-hooks.mjs";

globalThis.window = globalThis;
let set = [];
globalThis.SP_REACT = {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    useState: (first) => [set.length ? set.shift() : first, () => {}],
    useEffect: () => {}, useLayoutEffect: () => {}, useRef: (current) => ({ current }), useCallback: (fn) => fn,
};
globalThis.DFL = { findSP: () => null, staticClasses: {} };

const { LogModal, describe } = await import("../../src/log-view.ts");
const { logTime } = await import("../../src/pure.ts");
const { STRINGS } = await import("../../src/strings.ts");

const recording = (changes = {}) => ({ time: "2026-12-15 14:20:05", kind: "recording", method: "kms", width: 1280, height: 800, fps: 60,
    hdr: "", seconds: 35, file: "a.mp4", result: "saved", problems: [], fallback: null, ...changes });
const problem = (code, reason = { code: "", detail: "" }) => ({ code, reason });
const said = (entry, running) => { const { state, lines, problem } = describe(entry, running); return [state, lines, problem]; };

test("how a recording went", () => {
    assert.deepEqual(said(recording()), ["Saved", [], false]);
    assert.deepEqual(said(recording({ problems: [problem("slept")] })), ["Saved", [STRINGS.en["err.slept"]], false]);
    assert.deepEqual(said(recording({ problems: [problem("file_limit")] })), ["Saved", [STRINGS.en["err.file_limit"]], false]);
    assert.deepEqual(said(recording({ problems: [problem("mic_stopped")] })), ["Saved with a problem", [STRINGS.en["err.mic_stopped"]], true]);
    assert.deepEqual(said(recording({ result: "failed", problems: [problem("save_failed", { code: "space", detail: "" })] })),
        ["Not saved", [STRINGS.en["err.save_failed"], "Reason: There was no free space left"], true]);
    assert.deepEqual(said(recording({ result: "open" }), true), ["Recording now", [], false]);
    assert.deepEqual(said(recording({ result: "open" })), ["End not recorded", [], true]);
});

test("how it was recorded instead, and why", () => {
    assert.deepEqual(said(recording({ fallback: { way: "gst", reason: { code: "buffers", detail: "" } } })),
        ["Fallback method", ["Uses more CPU than usual", "Reason: The screen could not be read directly on the GPU"], true]);
    assert.deepEqual(said(recording({ fallback: { way: "ffmpeg", reason: null } }))[1].at(-1), "Reason: Not in the log");
    // The log's own words where they are not known here.
    assert.deepEqual(said(recording({ fallback: { way: "ffmpeg", reason: { code: "", detail: "zerocopy: new" } } }))[1].at(-1), "Details: zerocopy: new");
    assert.equal(said(recording({ fallback: { way: "switched", reason: { code: "format", detail: "" } } }))[0], "Switched while recording");
});

test("what else went wrong", () => {
    const entry = (kind, values) => ({ time: "2026-12-15 14:20:05", kind, ...values });
    assert.deepEqual(said(entry("start", { code: "start_failed", reason: { code: "no_screen", detail: "" } }))[0], "Did not start");
    assert.deepEqual(said(entry("start", { code: "output_missing", reason: { code: "", detail: "" } }))[1], [STRINGS.en["err.output_missing"]]);
    assert.deepEqual(said(entry("recovered", { file: "a" }))[2], false);
    assert.deepEqual(said(entry("recover_failed"))[2], true);
    assert.deepEqual(said(entry("transfer", { file: "a" }))[1], ["Could not be copied, moved or trimmed"]);
    assert.deepEqual(said(entry("problem", { code: "shot_failed", detail: "", reason: { code: "space", detail: "" } })),
        ["Problem", ["The HDR screenshot was not saved", "Reason: There was no free space left"], true]);
    assert.deepEqual(said(entry("problem", { code: "", detail: "new" }))[1], ["An unexpected error occurred", "Details: new"]);
    assert.deepEqual(said(entry("problem", { code: "remount_failed", detail: "" }))[1], [STRINGS.en["err.remount_failed"]]);
});

test("the replay's clips, and why it was turned off", () => {
    const entry = (kind, values) => ({ time: "2026-12-23 14:20:05", kind, ...values });
    assert.deepEqual(said(entry("replay", { file: "a_replay.mp4" })), ["Saved", [], false]);
    // Saved elsewhere than chosen is saved, and no problem.
    assert.deepEqual(said(entry("replay", { file: "a_replay.mp4", problems: [problem("replay_elsewhere")] })), ["Saved", [STRINGS.en["err.replay_elsewhere"]], false]);
    assert.deepEqual(said(entry("recovered", { file: "a_recovered.mp4", problems: [problem("saved_elsewhere")] })),
        ["Recovered", [STRINGS.en["log.recovered.note"], STRINGS.en["err.saved_elsewhere"]], false]);
    assert.deepEqual(said(recording({ problems: [problem("saved_elsewhere")] })), ["Saved", [STRINGS.en["err.saved_elsewhere"]], false]);
    assert.deepEqual(said(entry("problem", { code: "replay_stopped", detail: "", reason: { code: "space", detail: "" } })),
        ["Problem", [STRINGS.en["err.replay_stopped"], "Reason: There was no free space left"], true]);
    assert.deepEqual(said(entry("problem", { code: "replay_waits", detail: "", reason: { code: "", detail: "" } }))[1], [STRINGS.en["err.replay_waits"]]);
});

test("all the backend may say has its words", () => {
    const source = readFileSync(new URL("../../main.py", import.meta.url), "utf8");
    const part = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
    const names = (text) => [...text.matchAll(/"([a-z0-9_]+)"/g)].map((match) => match[1]);
    const reasons = [...part("LOG_REASONS = (", "\n)").matchAll(/, "([a-z_]+)"\)/g)].map((match) => match[1]);
    assert.ok(reasons.length > 10);
    const codes = names(part("RECORDING_CODES = (", "# The start of an error")).concat("mic_missing");
    const ways = ["pipewire", "kms", "gst", "ffmpeg", "ffmpeg_hdr", "composited", "switched"];
    const keys = [...reasons.concat("format").map((code) => `log.reason.${code}`), ...codes.map((code) => `err.${code}`), ...ways.map((way) => `log.way.${way}`)];
    for (const strings of Object.values(STRINGS)) {
        for (const key of keys) assert.ok(strings[key], key);
    }
});

const all = (node) => (Array.isArray(node) ? node.flatMap(all) : node && typeof node === "object" ? [node, ...all(node.children)] : []);
const cards = (entries, problems = false, running = false) => {
    set = [problems];
    return all(LogModal({ data: { entries, recording: running } })).filter((node) => node.props.entry).map((node) => [node.props.entry, node.props.shown.state]);
};

test("the list, and only its problems", () => {
    const [now, good, bad] = [recording({ result: "open" }), recording(), recording({ result: "failed" })];
    assert.deepEqual(cards([now, good, bad], false, true), [[now, "Recording now"], [good, "Saved"], [bad, "Not saved"]]);
    assert.deepEqual(cards([now, good, bad], true, true), [[bad, "Not saved"]]);
    // Only the newest can be the one running.
    assert.deepEqual(cards([good, now], false, true)[1], [now, "End not recorded"]);
});

test("a time is told from today", () => {
    const now = new Date(2026, 0, 1, 0, 5);
    assert.deepEqual(logTime("2026-01-01 00:01:59", now), { day: "today", clock: "00:01" });
    assert.deepEqual(logTime("2025-12-31 23:59:00", now), { day: "yesterday", clock: "23:59" });
    assert.deepEqual(logTime("2025-12-30 09:00:00", now), { day: "2025-12-30", clock: "09:00" });
});
