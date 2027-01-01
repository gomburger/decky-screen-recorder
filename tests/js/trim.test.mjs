// Cutting a part out of a recording (src/trim.ts) in the player: what the controller and
// touch do, what is asked of the backend, and what is shown after.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";

globalThis.window = globalThis;
let cells = [], at = 0, effects = [];
const cell = (first) => { const i = at++; if (!(i in cells)) cells[i] = typeof first === "function" ? first() : first; return i; };
const effect = (run, deps) => {
    const i = cell(null), last = cells[i];
    if (last && deps && deps.every((dep, j) => Object.is(dep, last.deps[j]))) return;
    cells[i] = { deps, end: last?.end };
    effects.push([i, run]);
};
globalThis.SP_REACT = {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    useState: (first) => {
        const i = cell(first);
        return [cells[i], (next) => { cells[i] = typeof next === "function" ? next(cells[i]) : next; }];
    },
    useRef: (current) => cells[cell({ current })],
    useCallback: (fn) => fn,
    useEffect: effect,
    useLayoutEffect() {},
};
globalThis.DFL = { findSP: () => null };

const { useTrim, TrimBar, TrimKeys, trimLength } = await import("../../src/trim.ts");
const { PlayerModal } = await import("../../src/player.ts");
const { answers } = await import("./support/fake-decky-api.mjs");
const { GamepadButton } = await import("./support/fake-decky-ui.mjs");
const { STRINGS } = await import("../../src/strings.ts");

const { DIR_LEFT, DIR_RIGHT } = GamepadButton;

const settle = () => new Promise(setImmediate);
const all = (node) => (Array.isArray(node) ? node.flatMap(all)
    : node && typeof node === "object" ? [node, ...all(node.children ?? []), ...all(node.props?.children ?? [])] : []);
const text = (node) => all(node).flatMap((one) => (one.children ?? []).filter((child) => typeof child === "string")).join(" ");
const RECORDING = { name: "Recording_20261231-120000_kms.mp4", size: 100 * 1024 ** 2 };

let video, frames, asked, saved, transfer, state, confirmed, yes, focused;
// The hook as the player has it, drawn again at each look.
const draw = () => {
    at = 0;
    const drawn = useTrim({ current: video }, { current: { ownerDocument: { defaultView: view, hasFocus: () => focused } } }, transfer, (trim, save) => { confirmed.push(trim); if (yes) save(); }, async (name) => { saved.push(name); });
    for (const [i, run] of effects.splice(0)) {
        cells[i].end?.();
        cells[i].end = run();
    }
    return drawn;
};
const view = { requestAnimationFrame: (run) => frames.push(run), cancelAnimationFrame: () => { frames.length = 0; } };
const begun = async (points = { keys: [0, 2, 4, 6, 8], duration: 10 }) => {
    answers.trim_points = async (name) => { asked.push(["points", name]); return points; };
    const told = await draw().begin(RECORDING);
    draw();
    return told;
};
const chosen = () => { const { start, end, side } = draw().trim; return [start, end, side]; };
const way = (button, is_repeat = false) => draw().props.onGamepadDirection({ detail: { button, is_repeat } });
const press = (name) => draw().props[name]({ stopPropagation() {} });
// As a hand would: to that side, A, one step that way for each, A.
const moved = (side, ...ways) => {
    way(side === "start" ? DIR_LEFT : DIR_RIGHT);
    press("onActivate");
    for (const one of ways) way(one);
    press("onActivate");
};
const about = (seconds) => assert.ok(Math.abs(video.currentTime - seconds) < 0.01, `${video.currentTime} is not ${seconds}`);

beforeEach(() => {
    for (const held of cells) if (held?.deps) held.end?.();
    cells = []; at = 0; effects = []; frames = []; asked = []; saved = []; confirmed = []; yes = true; focused = true; transfer = null; state = { transfer: null };
    video = { currentTime: 3, seeking: false, paused: false, ended: false,
        pause() { this.paused = true; }, play() { this.paused = false; return Promise.resolve(); } };
    answers.get_state = async () => state;
    answers.cancel_transfer = async () => { asked.push(["cancel"]); };
    answers.trim_recording = async (...args) => { asked.push(args); return { error: null, id: 7 }; };
});

test("a part is chosen with the controller, its picture in the player", async () => {
    assert.equal(await begun(), "");
    assert.deepEqual(asked, [["points", RECORDING.name]]);
    assert.deepEqual(chosen(), [0, 10, "start"]);
    assert.ok(video.paused);
    about(0);
    // Left and right go from one handle to the other, and move neither.
    assert.equal(way(DIR_RIGHT), true);
    way(DIR_RIGHT);
    assert.deepEqual(chosen(), [0, 10, "end"]);
    // The last picture there is, not the one after it.
    assert.ok(video.currentTime < 10);
    about(10);
    way(DIR_LEFT);
    assert.deepEqual(chosen(), [0, 10, "start"]);
    about(0);
    // Held after A, until A again.
    press("onActivate");
    way(DIR_RIGHT);
    way(DIR_RIGHT);
    assert.deepEqual(chosen(), [4, 10, "start"]);
    about(4);
    press("onActivate");
    way(DIR_RIGHT);
    assert.deepEqual(chosen(), [4, 10, "end"]);
    press("onActivate");
    way(DIR_LEFT);
    assert.deepEqual(chosen(), [4, 9.5, "end"]);
    about(9.5);
    // Within the pictures that are kept: at the time between two, either may show.
    assert.ok(video.currentTime < 9.5);
    press("onActivate");
    way(DIR_LEFT);
    assert.ok(video.currentTime > 4);
    way(DIR_RIGHT);
    // Up and down stay here as well: there is nothing to go to.
    assert.equal(way(9), true);
    assert.deepEqual(chosen(), [4, 9.5, "end"]);
});

test("B puts a held handle back, and only then leaves", async () => {
    await begun();
    moved("start", DIR_RIGHT);
    press("onActivate");
    way(DIR_RIGHT);
    way(DIR_RIGHT);
    assert.deepEqual(chosen(), [6, 10, "start"]);
    // Nothing else while it is held.
    for (const name of ["onSecondaryButton", "onOptionsButton"]) assert.equal(draw().props[name], undefined);
    press("onCancelButton");
    assert.deepEqual([...chosen(), draw().trim.held], [2, 10, "start", null]);
    about(2);
    press("onCancelButton");
    assert.equal(draw().trim, null);
});

test("one seek at a time, and the last place asked for is shown", async () => {
    await begun();
    press("onActivate");
    video.seeking = true;
    way(DIR_RIGHT);
    way(DIR_RIGHT);
    about(0);
    video.seeking = false;
    draw().seekOn();
    about(4);
    video.currentTime = 1;
    draw().seekOn();
    about(1);
});

test("held down it goes faster, and a press after is one step again", async () => {
    await begun({ keys: Array.from({ length: 900 }, (_, i) => i * 2), duration: 1800 });
    press("onActivate");
    way(DIR_RIGHT);
    for (let i = 0; i < 4; i++) way(DIR_RIGHT, true);
    assert.equal(chosen()[0], 10);
    way(DIR_RIGHT, true);
    assert.equal(chosen()[0], 40);
    for (let i = 0; i < 60; i++) way(DIR_RIGHT, true);
    assert.equal(chosen()[0], 1798);
    way(DIR_LEFT, true);
    assert.equal(chosen()[0], 1796);
    way(DIR_LEFT);
    assert.equal(chosen()[0], 1794);
});

test("the part plays from its start to its end, or until it is stopped or moved", async () => {
    await begun();
    moved("start", DIR_RIGHT);
    moved("end", DIR_LEFT);
    press("onOptionsButton");
    assert.ok(draw().trim.playing && !video.paused);
    about(2);
    video.currentTime = 9.4;
    frames.pop()();
    assert.ok(draw().trim.playing);
    video.currentTime = 9.51;
    frames.pop()();
    assert.ok(!draw().trim.playing && video.paused);
    about(9.5);
    assert.equal(draw().trim.at, null);
    for (const end of [() => press("onOptionsButton"), () => press("onActivate")]) {
        if (draw().trim.held) press("onActivate");
        press("onOptionsButton");
        assert.ok(draw().trim.playing);
        end();
        assert.ok(!draw().trim.playing && video.paused);
    }
});

const down = (button, is_repeat = false) => draw().props.onButtonDown({ detail: { button, is_repeat } });
const up = (button) => draw().props.onButtonUp({ detail: { button } });
const bumper = (button) => { down(button); up(button); };
const { BUMPER_LEFT, BUMPER_RIGHT } = GamepadButton;

test("L1 and R1 look around by two seconds, and leave the handles", async () => {
    await begun({ keys: [0, 2, 4, 6, 8, 10, 12, 14, 16, 18], duration: 20 });
    moved("start", DIR_RIGHT, DIR_RIGHT, DIR_RIGHT);
    bumper(BUMPER_LEFT);
    bumper(BUMPER_LEFT);
    assert.deepEqual([...chosen(), draw().trim.at], [6, 20, "start", 2]);
    about(2);
    for (let i = 0; i < 3; i++) bumper(BUMPER_LEFT);
    assert.equal(draw().trim.at, 0);
    // The first picture, not the time before it; and the last one.
    assert.ok(video.currentTime > 0);
    way(DIR_RIGHT);
    assert.deepEqual([...chosen(), draw().trim.at], [6, 20, "end", null]);
    about(20);
    bumper(BUMPER_LEFT);
    assert.equal(draw().trim.at, 18);
    bumper(BUMPER_RIGHT);
    bumper(BUMPER_RIGHT);
    assert.ok(draw().trim.at === 20 && video.currentTime < 20);
    // A is the handle's again, and L1 and R1 move it then.
    bumper(BUMPER_LEFT);
    press("onActivate");
    assert.deepEqual([draw().trim.at, !!draw().trim.held], [null, true]);
    about(20);
    bumper(BUMPER_LEFT);
    assert.deepEqual(chosen(), [6, 18, "end"]);
    press("onActivate");
    way(DIR_LEFT);
    press("onActivate");
    bumper(BUMPER_RIGHT);
    assert.deepEqual(chosen(), [8, 18, "start"]);
});

test("L1 and R1 go two seconds at a time however fast they are pressed", async () => {
    await begun({ keys: Array.from({ length: 900 }, (_, i) => i * 2), duration: 1800 });
    for (let i = 0; i < 12; i++) bumper(BUMPER_RIGHT);
    assert.equal(draw().trim.at, 24);
    press("onActivate");
    for (let i = 0; i < 12; i++) bumper(BUMPER_RIGHT);
    assert.equal(chosen()[0], 24);
});

const LONG = { keys: Array.from({ length: 900 }, (_, i) => i * 2), duration: 1800 };
const held = (t) => { t.mock.timers.enable({ apis: ["setTimeout"] }); return (ms) => t.mock.timers.tick(ms); };

test("held down, L1 and R1 go on until they are let go of, further after a while", async (t) => {
    await begun(LONG);
    const wait = held(t);
    const at = () => draw().trim.at;
    down(BUMPER_RIGHT);
    wait(399);
    assert.equal(at(), 2);
    wait(1);
    assert.equal(at(), 4);
    for (const next of [6, 8, 10]) { wait(50); assert.equal(at(), next); }
    // Sixty such steps are all of it.
    for (const next of [40, 70]) { wait(50); assert.equal(at(), next); }
    // Another button let go of is not this one.
    up(GamepadButton.OK);
    wait(50);
    assert.equal(at(), 100);
    up(BUMPER_RIGHT);
    wait(5000);
    assert.equal(at(), 100);
    // From the start again, the other way, and the one pressed last is the one gone on with.
    down(BUMPER_RIGHT);
    down(BUMPER_LEFT);
    assert.equal(at(), 100);
    wait(400);
    assert.equal(at(), 98);
    // Where Steam does tell again, it is not gone on with twice.
    down(BUMPER_LEFT, true);
    assert.equal(at(), 98);
    up(BUMPER_LEFT);
    // The held handle too, as far as it goes.
    press("onActivate");
    down(BUMPER_RIGHT);
    wait(400);
    assert.equal(chosen()[0], 4);
    for (let i = 0; i < 100; i++) wait(50);
    assert.deepEqual(chosen(), [1798, 1800, "start"]);
});

test("never beyond an end of the recording, and in a short one no less than two seconds", async (t) => {
    await begun({ keys: [0, 2, 4, 6, 8, 10, 12, 14, 16, 18], duration: 20 });
    const wait = held(t);
    down(BUMPER_RIGHT);
    wait(400);
    for (let i = 0; i < 6; i++) wait(50);
    assert.equal(draw().trim.at, 16);
    for (let i = 0; i < 6; i++) wait(50);
    assert.equal(draw().trim.at, 20);
    // Nothing is asked of the player there any more.
    video.currentTime = 1;
    wait(1000);
    assert.equal(video.currentTime, 1);
});

for (const [what, act] of [
    ["A", () => press("onActivate")], ["another way", () => way(DIR_RIGHT)], ["playing", () => press("onOptionsButton")],
    ["touch", () => draw().press.put(50, true)], ["leaving it", () => press("onCancelButton")],
    ["being asked whether to save", () => { yes = false; press("onSecondaryButton"); }], ["focus gone elsewhere", () => { focused = false; }],
]) test(`${what} ends what a held L1 or R1 goes on with`, async (t) => {
    await begun(LONG);
    moved("start", DIR_RIGHT);
    const wait = held(t);
    down(BUMPER_RIGHT);
    wait(450);
    act();
    const before = JSON.stringify(draw().trim);
    for (let i = 0; i < 5; i++) wait(400);
    focused = true;
    wait(400);
    assert.equal(JSON.stringify(draw().trim), before);
});

test("two seconds on is the next keyframe, also where it is told a little further", async () => {
    await begun({ keys: [0, 2.0006, 3.9998, 6.001], duration: 9 });
    press("onActivate");
    for (const at of [2.0006, 3.9998, 6.001]) {
        bumper(BUMPER_RIGHT);
        assert.equal(chosen()[0], at);
    }
    for (const at of [3.9998, 2.0006, 0]) {
        bumper(BUMPER_LEFT);
        assert.equal(chosen()[0], at);
    }
});

test("left and right seek while it plays, within the part", async () => {
    await begun({ keys: [0, 2, 4, 6, 8, 10, 12, 14, 16, 18], duration: 20 });
    moved("start", DIR_RIGHT);
    moved("end", DIR_LEFT);
    press("onOptionsButton");
    way(DIR_RIGHT);
    about(7);
    way(DIR_LEFT);
    way(DIR_LEFT);
    about(2);
    assert.ok(draw().trim.playing && !video.paused);
    // From where the last one goes, before it is there.
    video.seeking = true;
    way(DIR_RIGHT);
    way(DIR_RIGHT);
    about(2);
    video.seeking = false;
    draw().seekOn();
    about(12);
    // L1 and R1 are for when it does not play.
    bumper(BUMPER_RIGHT);
    about(12);
    way(DIR_RIGHT);
    way(DIR_RIGHT);
    about(19.5);
    assert.deepEqual(chosen(), [2, 19.5, "end"]);
});

test("the part plays from the place looked at, and stays where it is stopped", async () => {
    await begun({ keys: [0, 2, 4, 6, 8, 10, 12, 14, 16, 18], duration: 20 });
    moved("start", DIR_RIGHT, DIR_RIGHT);
    bumper(BUMPER_RIGHT);
    press("onOptionsButton");
    about(6);
    assert.equal(draw().trim.at, null);
    video.currentTime = 9.3;
    press("onOptionsButton");
    assert.deepEqual([draw().trim.playing, draw().trim.at], [false, 9.3]);
    about(9.3);
    press("onOptionsButton");
    about(9.3);
    press("onOptionsButton");
    // Outside of it, from its start.
    way(DIR_LEFT);
    bumper(BUMPER_LEFT);
    assert.equal(draw().trim.at, 2);
    press("onOptionsButton");
    about(4);
});

test("it is asked before it is saved, and nothing changes on a no", async () => {
    await begun();
    moved("start", DIR_RIGHT);
    yes = false;
    press("onSecondaryButton");
    assert.deepEqual(confirmed.map(({ start, end }) => [start, end]), [[2, 10]]);
    assert.deepEqual([asked.length, draw().trim.saving, chosen()], [1, false, [2, 10, "start"]]);
    // Playing, it stops first.
    press("onOptionsButton");
    press("onSecondaryButton");
    assert.ok(!draw().trim.playing && video.paused && confirmed.length === 2);
});

test("X saves it and the new recording is shown", async () => {
    await begun();
    // All of it is no part.
    draw().props.onSecondaryButton();
    assert.equal(asked.length, 1);
    moved("start", DIR_RIGHT);
    draw().props.onSecondaryButton();
    draw().props.onSecondaryButton();
    await settle();
    assert.deepEqual([asked.slice(1), confirmed.length], [[[RECORDING.name, 2, 10]], 1]);
    assert.ok(draw().trim.saving);
    // Nothing moves meanwhile, and another's end is not this one's.
    way(DIR_RIGHT);
    press("onActivate");
    press("onOptionsButton");
    transfer = { id: 6, running: false, done: 1, name: "other.mp4" };
    draw();
    transfer = { id: 7, running: true, done: 0, percent: 40 };
    assert.equal(draw().percent, 40);
    assert.deepEqual([chosen(), draw().trim.playing, saved], [[2, 10, "start"], false, []]);
    transfer = { id: 7, running: false, done: 1, name: "cut.mp4" };
    draw();
    await settle();
    assert.deepEqual(saved, ["cut.mp4"]);
    assert.equal(draw().trim, null);
});

test("one saved before its events are heard is shown too", async () => {
    await begun();
    moved("start", DIR_RIGHT);
    state = { transfer: { id: 7, running: false, done: 1, name: "cut.mp4" } };
    draw().props.onSecondaryButton();
    await settle();
    transfer = state.transfer;
    draw();
    await settle();
    assert.deepEqual(saved, ["cut.mp4"]);
    assert.equal(draw().trim, null);
});

test("what could not be saved is told, and what was chosen stays", async () => {
    await begun();
    moved("start", DIR_RIGHT);
    for (const [error, told] of [["transfer_no_space", "trim.no_space"], ["transfer_busy", "transfer.busy"], ["transfer_failed", "trim.failed"]]) {
        answers.trim_recording = async () => ({ error });
        draw().props.onSecondaryButton();
        await settle();
        const { trim } = draw();
        assert.deepEqual([trim.error, trim.saving, trim.start], [told, false, 2]);
        assert.ok(STRINGS.en[told]);
    }
    for (const [more, told] of [[{ failed: 1, error: "transfer_failed" }, "trim.failed"], [{ cancelled: true }, ""]]) {
        answers.trim_recording = async () => ({ id: 7 });
        transfer = null;
        draw().props.onSecondaryButton();
        await settle();
        transfer = { id: 7, running: false, done: 0, ...more };
        draw();
        assert.deepEqual([draw().trim.error, draw().trim.saving], [told, false]);
    }
    // Gone with the next move.
    answers.trim_recording = async () => ({ error: "transfer_failed" });
    draw().props.onSecondaryButton();
    await settle();
    way(DIR_RIGHT);
    assert.equal(draw().trim.error, "");
    assert.deepEqual(saved, []);
});

test("an answer that comes once another recording is shown begins nothing", async () => {
    let shown = true, answer;
    answers.trim_points = () => new Promise((resolve, reject) => { answer = { resolve, reject }; });
    for (const come of [() => answer.resolve({ keys: [0, 2], duration: 10 }), () => answer.resolve(null), () => answer.reject(new Error())]) {
        const told = draw().begin(RECORDING, () => shown);
        shown = false;
        come();
        assert.equal(await told, "");
        assert.deepEqual([draw().trim, video.paused], [null, false]);
        shown = true;
    }
});

test("a save the plugin knows nothing of any more has failed", async (t) => {
    t.mock.timers.enable({ apis: ["setInterval"] });
    await begun();
    moved("start", DIR_RIGHT);
    transfer = { id: 7, running: true, percent: 40 };
    state = { transfer };
    draw().props.onSecondaryButton();
    await settle();
    draw();
    const asks = async () => { t.mock.timers.tick(1000); await settle(); return draw().trim; };
    assert.ok((await asks()).saving);
    // Nothing is told while it begins anew.
    answers.get_state = async () => { throw new Error(); };
    assert.ok((await asks()).saving);
    answers.get_state = async () => ({ transfer: null });
    const { saving, job, error, start } = await asks();
    assert.deepEqual([saving, job, error, start], [false, null, "trim.failed", 2]);
    press("onCancelButton");
    assert.equal(draw().trim, null);
});

test("B before a save has begun leaves, and stops it as it begins", async () => {
    let answer;
    for (const [come, stopped] of [[() => answer.resolve({ id: 7 }), true], [() => answer.resolve({ error: "transfer_failed" }), false], [() => answer.reject(new Error()), false]]) {
        await begun();
        moved("start", DIR_RIGHT);
        answers.trim_recording = () => new Promise((resolve, reject) => { answer = { resolve, reject }; });
        press("onSecondaryButton");
        asked = [];
        press("onCancelButton");
        assert.deepEqual([draw().trim, asked], [null, []]);
        come();
        await settle();
        assert.deepEqual([draw().trim, asked], [null, stopped ? [["cancel"]] : []]);
    }
});

test("a press after B, before the next drawing, does nothing", async () => {
    await begun();
    moved("start", DIR_RIGHT);
    press("onOptionsButton");
    const { props, press: touched } = draw();
    props.onCancelButton({ stopPropagation() {} });
    for (const follow of frames.splice(0)) follow();
    asked = [];
    for (const name of ["onActivate", "onOptionsButton", "onSecondaryButton"]) assert.equal(props[name](), true);
    for (const button of [DIR_LEFT, GamepadButton.BUMPER_RIGHT]) {
        assert.equal(props.onGamepadDirection({ detail: { button } }), true);
        props.onButtonDown({ detail: { button } });
    }
    assert.equal(props.onCancelButton({ stopPropagation() {} }), true);
    for (const name of ["preview", "save", "cancel", "choose", "hold", "put"]) touched[name](1, true);
    assert.deepEqual([draw().trim, asked, confirmed], [null, [], []]);
});

test("B leaves it, and stops a save under way first", async () => {
    await begun();
    moved("start", DIR_RIGHT);
    draw().props.onSecondaryButton();
    await settle();
    let kept = 0;
    const event = { stopPropagation: () => kept++ };
    assert.equal(draw().props.onCancelButton(event), true);
    assert.deepEqual(asked.at(-1), ["cancel"]);
    assert.ok(draw().trim);
    transfer = { id: 7, running: false, done: 0, cancelled: true };
    draw();
    assert.equal(draw().props.onCancelButton(event), true);
    assert.equal(kept, 2);
    assert.equal(draw().trim, null);
});

test("a recording that cannot be cut says so", async () => {
    for (const points of [null, { keys: [0], duration: 0.9 }]) {
        assert.equal(await begun(points), "trim.cannot");
        assert.equal(draw().trim, null);
    }
    answers.trim_points = async () => { throw new Error(); };
    assert.equal(await draw().begin(RECORDING), "trim.cannot");
});

test("touch takes the nearer handle and drags it", async () => {
    await begun();
    const bar = () => { const { trim, press, head } = draw(); at = 1000; return TrimBar({ trim, put: press.put, head }).props; };
    const event = (clientX) => ({ clientX, pointerId: 1, preventDefault() {}, currentTarget: { getBoundingClientRect: () => ({ left: 100, width: 500 }), setPointerCapture() {} } });
    bar().onPointerMove(event(300));
    assert.deepEqual(chosen(), [0, 10, "start"]);
    bar().onPointerDown(event(500));
    assert.deepEqual(chosen(), [0, 8, "end"]);
    // Past the other one it stays the one taken.
    bar().onPointerMove(event(150));
    assert.deepEqual(chosen(), [0, 1, "end"]);
    bar().onPointerMove(event(450));
    bar().onPointerUp(event(450));
    bar().onPointerMove(event(600));
    assert.deepEqual(chosen(), [0, 7, "end"]);
    // Held with the controller, it is let go of.
    press("onActivate");
    bar().onPointerDown(event(210));
    assert.equal(draw().trim.held, null);
    assert.deepEqual(chosen(), [2, 7, "start"]);
});

test("a held handle has arrows, faint where it goes no further", async () => {
    await begun();
    const arrows = () => { const { trim, press: { put } } = draw(); at = 1000; return all(TrimBar({ trim, put })).filter((node) => node.type === "path").map((node) => node.props.opacity); };
    assert.deepEqual(arrows(), []);
    press("onActivate");
    assert.deepEqual(arrows(), [0.3, 1]);
    way(DIR_RIGHT);
    assert.deepEqual(arrows(), [1, 1]);
    press("onActivate");
    way(DIR_RIGHT);
    press("onActivate");
    assert.deepEqual(arrows(), [1, 0.3]);
});

test("the place looked at is on the bar, with its time in place of one it would be over", async () => {
    await begun({ keys: [0, 2, 4, 6, 8, 10, 12, 14, 16, 18], duration: 20 });
    const times = () => { const { trim, press: { put } } = draw(); at = 1000; return all(TrimBar({ trim, put })).filter((node) => /^\d+:/.test(node.children?.[0] ?? "")).map((node) => node.children[0]); };
    assert.deepEqual(times(), ["0:00.0", "0:20.0"]);
    bumper(BUMPER_RIGHT);
    assert.deepEqual(times(), ["0:20.0", "0:02.0"]);
    bumper(BUMPER_RIGHT);
    assert.deepEqual(times(), ["0:00.0", "0:20.0", "0:04.0"]);
});

test("the line under the bar tells the buttons as they are now", async () => {
    await begun();
    const en = STRINGS.en;
    const line = () => { const { trim, press, percent } = draw(); return TrimKeys({ trim, press, percent }); };
    const has = (told, ...keys) => keys.forEach((key) => assert.ok(told.includes(en[key]), `${key}: ${told}`));
    has(text(line()), "trim.side", "trim.seek", "trim.adjust", "trim.preview", "trim.save", "transfer.cancel");
    const save = () => all(line()).find((node) => node.props?.key === "trim.save").props;
    assert.equal(save().onClick, undefined);
    for (const side of ["start", "end"]) {
        way(side === "start" ? DIR_LEFT : DIR_RIGHT);
        press("onActivate");
        assert.equal(text(line()), [en[`trim.move.${side}`], en["trim.seek"], en["trim.done"], en["trim.revert"]].join(" "));
        if (side === "end") way(DIR_LEFT);
        press("onActivate");
    }
    assert.equal(typeof save().onClick, "function");
    assert.equal(trimLength(draw().trim), "0:09.5 · about 95 MB");
    press("onOptionsButton");
    has(text(line()), "player.seek", "trim.stop", "trim.save");
    assert.ok(!text(line()).includes(en["trim.side"]));
    save().onClick();
    await settle();
    transfer = { id: 7, running: true, percent: 30 };
    assert.match(text(line()), /Saving… 30% Cancel/);
});

// ---- In the player ----

test("Trim is first of the options, and the player goes on to the part", async () => {
    const other = { name: "Recording_20261231-110000_kms.mp4", size: 1 };
    const cut = { name: "Recording_20261231-120000_kms_cut.mp4", size: 1 };
    const opened = [];
    globalThis.DFL.showModal = (node) => opened.push(node);
    let events = {};
    answers.get_state = async () => events;
    // One more was saved meanwhile.
    answers.list_recordings = async () => ({ items: [{ name: "Recording_20261231-130000_kms.mp4", size: 1 }, cut, RECORDING, other] });
    answers.trim_points = async () => ({ keys: [0, 2, 4], duration: 6 });
    const player = () => {
        at = 0;
        const node = PlayerModal({ items: [RECORDING, other], index: 0, baseUrl: "/", infos: { [RECORDING.name]: {}, [other.name]: {}, [cut.name]: {} } });
        const nodes = all(node);
        return { nodes, video: nodes.find((one) => one.type === "Focusable").props, title: text(nodes[1] ?? node) };
    };
    const choose = async () => {
        player().video.onMenuButton();
        const cellsHeld = cells;
        cells = []; at = 0;
        const { type: Options, props } = opened.pop();
        const buttons = all(Options(props)).filter((node) => node.type === "DialogButton");
        const locked = all((at = 0, cells = [], Options({ ...props, busy: true }))).filter((node) => node.type === "DialogButton");
        cells = cellsHeld;
        assert.match(text(buttons[0]), /^Trim$/);
        assert.ok(locked[0].props.disabled && !buttons[0].props.disabled);
        effects = [];
        props.onChoose("trim");
        await settle();
    };
    assert.ok(!player().nodes.some((node) => node.type === TrimBar));
    // The marks beside the player's keys leave their room to the bar's.
    const marks = () => { const [mark] = player().nodes.filter((node) => (node.children ?? []).some((child) => child?.props?.className === "sr-mark sr-mark-options")); return mark.props.style.display; };
    assert.equal(marks(), "flex");
    await choose();
    assert.equal(marks(), "none");
    let drawn = player();
    assert.ok(drawn.nodes.some((node) => node.type === TrimBar) && drawn.nodes.some((node) => node.type === TrimKeys));
    assert.match(text(drawn.nodes), /Trim\b.*2026-12-31 12:00:00.*0:06\.0 · about 100 MB/);
    assert.ok(!/1 \/ 2/.test(text(drawn.nodes)));
    // Nothing of the player's own is under the buttons meanwhile.
    assert.equal(drawn.video.onMenuButton, undefined);
    drawn.video.onActivate();
    player().video.onGamepadDirection({ detail: { button: DIR_RIGHT } });
    player().video.onActivate();
    assert.match(text(player().nodes), /0:04\.0/);
    // Asked first, with what it will be.
    const answer = () => { const { props } = opened.pop(); return [props, `${props.strTitle} ${text(props.strDescription)}`]; };
    player().video.onSecondaryButton();
    const [question, told] = answer();
    assert.equal(told, `${STRINGS.en["trim.save.title"]} 0:02.0 – 0:06.0 (0:04.0 · about 67 MB) ${STRINGS.en["trim.save.body"]}`);
    assert.ok(!/Saving/.test(text(player().nodes)));
    // What went wrong is told in the title, in place of the date.
    answers.trim_recording = async () => ({ error: "transfer_no_space" });
    question.onOK();
    await settle();
    assert.match(text(player().nodes), /Trim\b.*Not enough free space to save it/);
    answers.trim_recording = async () => ({ error: null, id: 7 });
    // Saved: as the backend has it, before the one it is of.
    events = { transfer: { id: 7, mode: "trim", running: false, done: 1, name: cut.name } };
    player().video.onSecondaryButton();
    answer()[0].onOK();
    await settle();
    await settle();
    drawn = player();
    assert.equal(marks(), "flex");
    assert.ok(!drawn.nodes.some((node) => node.type === TrimBar));
    assert.match(text(drawn.nodes), /2026-12-31 12:00:00.*KMS · Trimmed.*2 \/ 4/);
});

test("the player's part is of the recording it shows, and a damaged one plays on only where it played", async () => {
    const other = { name: "Recording_20261231-110000_kms.mp4", size: 1 };
    const opened = [];
    globalThis.DFL.showModal = (node) => opened.push(node);
    globalThis.SP_REACTDOM = { createPortal: (children) => ({ type: "portal", props: {}, children: [children] }) };
    answers.get_state = async () => ({});
    const page = { createElement: () => ({ style: {} }), body: {}, defaultView: { innerWidth: 1280, innerHeight: 800 } };
    let loaded;
    const element = { currentTime: 3, duration: 6, paused: false, error: { code: 3 }, ownerDocument: page, load() { this.paused = false; },
        pause() { this.paused = true; }, play() { this.paused = false; return Promise.resolve(); }, addEventListener: (_, run) => { loaded = run; } };
    // With the video in its box, which an effect makes.
    const { useLayoutEffect } = SP_REACT;
    const player = () => {
        let nodes;
        for (const last of [false, true]) {
            at = 0;
            SP_REACT.useLayoutEffect = (run) => { if (last && String(run).includes("setBox(")) run(); };
            nodes = all(PlayerModal({ items: [RECORDING, other], index: 0, baseUrl: "/", infos: { [RECORDING.name]: {}, [other.name]: {} } }));
            for (const { props } of nodes) if (props?.ref && !props.ref.current) props.ref.current = element;
        }
        at = 0;
        SP_REACT.useLayoutEffect = useLayoutEffect;
        nodes = all(PlayerModal({ items: [RECORDING, other], index: 0, baseUrl: "/", infos: { [RECORDING.name]: {}, [other.name]: {} } }));
        return { props: nodes.find((one) => one.type === "Focusable").props, video: nodes.filter((one) => one.type === "video").at(-1).props, trims: nodes.some((node) => node.type === TrimBar) };
    };
    let answer;
    const choose = () => {
        answers.trim_points = () => new Promise((resolve) => { answer = resolve; });
        player().props.onMenuButton();
        opened.pop().props.onChoose("trim");
        player();
    };
    const come = async () => { answer({ keys: [0, 2, 4], duration: 6 }); await settle(); return player().trims; };
    // L1 and R1 go on, or Y fills the screen, before it can be told where to cut it.
    const step = (button) => { player().props.onButtonDown({ detail: { button } }); player(); };
    choose();
    step(GamepadButton.BUMPER_RIGHT);
    assert.equal(await come(), false);
    step(GamepadButton.BUMPER_LEFT);
    choose();
    player().props.onOptionsButton();
    player();
    assert.equal(await come(), false);
    player().props.onOptionsButton();
    // Loaded anew past the damaged place, it begins to play by itself.
    const damaged = () => { element.currentTime = 3; player().video.onError({ target: element }); loaded(); return [element.currentTime, element.paused]; };
    assert.deepEqual(damaged(), [4, false]);
    choose();
    assert.equal(await come(), true);
    assert.deepEqual(damaged(), [4, true]);
    player().props.onOptionsButton();
    assert.deepEqual(damaged(), [4, false]);
});
