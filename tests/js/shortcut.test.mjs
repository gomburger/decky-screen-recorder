// The recording shortcut: its popup, what it warns about, and what its press does here.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, asked, listeners } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
// Hooks enough to draw the popup again with what it has set.
let cells = [], at = 0;
const cell = (first) => { const i = at++; if (!(i in cells)) cells[i] = first; return i; };
globalThis.SP_REACT = {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    useState: (first) => {
        const i = cell(first);
        return [cells[i], (next) => { cells[i] = typeof next === "function" ? next(cells[i]) : next; }];
    },
    useRef: (current) => cells[cell({ current })],
    useEffect: (run) => { const i = cell(null); if (!cells[i]) { cells[i] = true; run(); } },
    useLayoutEffect: () => {},
};
let shown, went;
globalThis.DFL = {
    findSP: () => null,
    showModal: (modal) => { shown = modal; },
    Navigation: { CloseSideMenus: () => went.push("closed"), Navigate: (route) => went.push(route) },
};
const played = [];
globalThis.Audio = class {
    constructor(url) { this.url = url; }
    play() { played.push(this.url.split("_").pop()); return Promise.resolve(); }
};

const { ButtonGlyph } = await import("../../src/shared.ts");
const { ShortcutModal, openShortcut, otherControllers, shortcutLabel, steamUse } = await import("../../src/shortcut.ts");
const { loadRecordingSounds } = await import("../../src/steam-internals.ts");
const watch = await import("../../src/watch.ts");

const turn = () => new Promise((done) => setTimeout(done));
const all = (node) => (node && typeof node === "object" ? [node, ...(node.children ?? []).flat().flatMap(all)] : []);
let saved, closed;
function popup(chosen, more = {}) {
    cells = []; saved = []; closed = 0;
    const draw = () => {
        at = 0;
        const nodes = all(ShortcutModal({ buttons: ["steam", "menu", "a", "r1"], chosen, closeModal: () => closed++, onSaved: (s) => saved.push(s), ...more }));
        const line = (height) => {
            const note = nodes.find((n) => n.props?.style?.minHeight === height);
            return { text: JSON.stringify(note), glyphs: all(note).filter((n) => n.type === ButtonGlyph).map((n) => n.props.name), color: note.props.style.color };
        };
        return { lists: nodes.filter((n) => n.type === "Dropdown"), buttons: nodes.filter((n) => n.type === "DialogButton" && !n.props["aria-label"]),
            reset: nodes.find((n) => n.props?.["aria-label"] === "Reset"), text: JSON.stringify(nodes[0]),
            note: line("34px"), other: line("18px") };
    };
    return draw;
}

beforeEach(() => {
    shown = null; went = []; asked.length = played.length = 0;
    globalThis.settingsStore = { m_ClientSettings: { gamerecording_background_mode: 2 } };
    answers.set_shortcut_buttons = (buttons) => Promise.resolve({ chosen: buttons });
});

test("what Steam does with a combination", () => {
    assert.equal(steamUse(["steam", "menu"]), "");
    assert.equal(steamUse(["a", "steam"]), "record");
    assert.equal(steamUse(["l4", "a"]), "");
    assert.equal(shortcutLabel(["steam", "menu"]), "STEAM + Menu (☰)");
});

test("a button is Steam's picture of it, or its name where that is gone", () => {
    const file = (name) => { cells = []; at = 0; return all(ButtonGlyph({ name }))[1].props.src.split("/").pop(); };
    assert.deepEqual(["steam", "qam", "l3", "r5", "a", "up"].map(file),
        ["sd_button_steam.svg", "sd_button_aux.svg", "shared_lstick_click.svg", "sd_r5.svg", "shared_button_a.svg", "shared_dpad_up.svg"]);
    file("menu");
    at = 0;
    all(ButtonGlyph({ name: "menu" }))[1].props.onError();
    at = 0;
    assert.deepEqual(ButtonGlyph({ name: "menu" }).children, ["Menu (☰)"]);
});

test("a line of its own tells what the shortcut is on other controllers", () => {
    assert.equal(otherControllers(["l3", "r3"]), "");
    assert.equal(otherControllers(["a", "steam"]), otherControllers(["steam", "menu"]));
    for (const name of ["qam", "l4", "r4", "l5", "r5"]) assert.ok(otherControllers(["steam", name]).endsWith(`without {${name}}`), name);

    const draw = popup(["steam", "menu"]);
    const grey = draw().other.color;
    assert.ok(draw().other.text.includes("The Xbox, PS or HOME button is "));
    assert.deepEqual(draw().other.glyphs, ["steam"]);
    draw().lists[1].props.onChange({ data: "a" });  // beside a warning, and not as one
    assert.notEqual(draw().note.color, grey);
    assert.deepEqual([draw().other.glyphs, draw().other.color], [["steam"], grey]);
    draw().lists[1].props.onChange({ data: "r5" });
    assert.ok(draw().other.text.includes("Not for controllers without"));
    assert.deepEqual(draw().other.glyphs, ["r5"]);
    draw().lists[0].props.onChange({ data: "l4" });
    assert.deepEqual(draw().other.glyphs, ["l4", "r5"]);
    // While pressing it is empty, and keeps its place.
    answers.capture_shortcut = () => new Promise(() => {});
    draw().buttons[0].props.onClick();
    assert.deepEqual(draw().other.glyphs, []);
    assert.ok(!draw().other.text.includes("controllers"));
});

test("two lists, neither offering the other's button, and a save", async () => {
    const draw = popup(["steam", "menu"]);
    draw().buttons[2].props.onClick();  // Cancel
    assert.deepEqual([saved, closed, asked], [[], 1, []]);
    closed = 0;
    assert.deepEqual(draw().lists[1].props.rgOptions.map((o) => o.data), ["menu", "a", "r1"]);
    draw().lists[1].props.onChange({ data: "r1" });
    assert.ok(draw().text.includes("takes a screenshot"));
    draw().buttons[1].props.onClick();
    await turn();
    assert.equal(shown, null);
    assert.deepEqual([saved, closed], [[{ chosen: ["steam", "r1"] }], 1]);
});

test("with nothing else to say, the note tells that the game may get the buttons, with STEAM's and ⋯'s pictures", async () => {
    const draw = popup(["steam", "menu"]);
    assert.ok(draw().note.text.includes("the game gets these presses too"));
    assert.deepEqual(draw().note.glyphs, ["steam", "qam"]);
    draw().lists[1].props.onChange({ data: "r1" });  // Steam's screenshot: that is said instead
    assert.ok(draw().note.text.includes("takes a screenshot"));
    assert.deepEqual(draw().note.glyphs, []);
    answers.capture_shortcut = () => new Promise(() => {});
    draw().buttons[0].props.onClick();  // and while pressing, what to press
    assert.ok(draw().note.text.includes("then let go"));
    assert.deepEqual(draw().note.glyphs, []);
});

test("STEAM + A warns: settings, ignore or cancel", async () => {
    const warn = () => { shown = null; const draw = popup(["steam", "a"]); draw().buttons[1].props.onClick(); return shown?.props; };
    assert.ok(warn());
    await turn();
    assert.deepEqual([saved, closed], [[], 0]);  // canceled: nothing is set
    warn().onMiddleButton();
    await turn();
    assert.deepEqual([saved.length, closed, went], [1, 1, []]);
    warn().onOK();
    await turn();
    assert.deepEqual([saved.length, went], [1, ["closed", "/settings/gamerecording"]]);
    settingsStore.m_ClientSettings.gamerecording_background_mode = 0;
    assert.equal(warn(), undefined);
    await turn();
    assert.equal(saved.length, 1);
});

test("the replay's shortcut is another one, not the recording's again", async () => {
    answers.set_replay_shortcut_buttons = (buttons) => Promise.resolve({ replay: buttons });
    const draw = popup(["steam", "r1"], { kind: "replay", taken: ["steam", "menu"] });
    assert.ok(draw().text.includes("Replay Save Shortcut"));
    draw().lists[1].props.onChange({ data: "menu" });
    assert.ok(draw().note.text.includes("The same as the recording shortcut"));
    draw().buttons[1].props.onClick();
    await turn();
    assert.deepEqual([saved, closed, asked], [[], 0, []]);
    draw().lists[1].props.onChange({ data: "a" });
    globalThis.settingsStore.m_ClientSettings.gamerecording_background_mode = 0;
    draw().buttons[1].props.onClick();
    await turn();
    assert.deepEqual([saved, asked], [[{ replay: ["steam", "a"] }], ["set_replay_shortcut_buttons"]]);
    delete answers.set_replay_shortcut_buttons;
    // Each popup starts with its own buttons, and is told the other's.
    const prefs = { shortcut_buttons: ["steam", "menu"], replay_shortcut_buttons: ["steam", "r5"] };
    for (const [kind, own, other] of [["record", "shortcut_buttons", "replay_shortcut_buttons"], ["replay", "replay_shortcut_buttons", "shortcut_buttons"]]) {
        openShortcut(kind, { buttons: [], prefs }, () => {});
        assert.deepEqual([shown.props.kind, shown.props.chosen, shown.props.taken], [kind, prefs[own], prefs[other]]);
    }
});

test("pressing fills the lists, and saves nothing", async () => {
    const draw = popup(["steam", "menu"]);
    answers.capture_shortcut = () => Promise.resolve({ buttons: ["l4", "r4"] });
    draw().buttons[0].props.onClick();
    await turn();
    assert.deepEqual(draw().lists.map((l) => l.props.selectedOption), ["l4", "r4"]);
    answers.capture_shortcut = () => Promise.resolve({ buttons: ["a"] });
    draw().buttons[0].props.onClick();
    assert.ok(draw().lists[0].props.disabled);
    await turn();
    assert.ok(draw().text.includes("then let go"));
    assert.deepEqual([draw().lists[0].props.selectedOption, saved], ["l4", []]);
});

test("what is held while pressing shows in the lists, and the buttons before once let go", async () => {
    const draw = popup(["steam", "menu"]);
    const shows = () => draw().lists.map((l) => [l.props.selectedOption, l.props.rgOptions.some((o) => o.data === l.props.selectedOption)]);
    const hold = (...shortcut_pressed) => listeners.forEach((listener) => listener({ shortcut_pressed }));
    hold("a");  // not waited for
    assert.deepEqual(shows(), [["steam", true], ["menu", true]]);
    let give;
    answers.capture_shortcut = () => new Promise((done) => { give = done; });
    draw().buttons[0].props.onClick();
    assert.deepEqual(shows(), [["steam", true], ["menu", true]]);
    const dim = () => draw().lists.map((l) => l.props.disabled);
    assert.deepEqual(dim(), [true, true]);
    hold("menu");
    assert.deepEqual(shows(), [["menu", true], [undefined, false]]);
    assert.deepEqual(dim(), [false, false]);
    hold("menu", "a");
    assert.deepEqual(shows(), [["menu", true], ["a", true]]);
    hold();
    assert.deepEqual(shows(), [["steam", true], ["menu", true]]);
    hold("menu", "a");
    give({ buttons: ["a", "r1"] });
    await turn();
    assert.deepEqual(shows(), [["a", true], ["r1", true]]);
});

test("the button touched again while it waits leaves all as it was, with no word of it", async () => {
    const draw = popup(["steam", "menu"]);
    draw().lists[1].props.onChange({ data: "r1" });
    let give;
    answers.capture_shortcut = () => new Promise((done) => { give = done; });
    answers.cancel_shortcut_capture = () => { give({ buttons: [] }); return Promise.resolve({}); };
    const before = draw().note.text;
    draw().buttons[0].props.onClick();
    assert.ok(JSON.stringify(draw().buttons[0]).includes("Waiting"));
    draw().buttons[0].props.onClick();
    await turn();
    assert.deepEqual(asked, ["capture_shortcut", "cancel_shortcut_capture"]);
    assert.ok(JSON.stringify(draw().buttons[0]).includes("Press to Set"));
    assert.deepEqual([draw().lists.map((l) => l.props.selectedOption), draw().note.text], [["steam", "r1"], before]);
    // Out of time the next time, that is said.
    draw().buttons[0].props.onClick();
    give({ buttons: [] });
    await turn();
    assert.notEqual(draw().note.text, before);
    delete answers.cancel_shortcut_capture;
});

test("reset goes back to the stored buttons, and is there only for others", async () => {
    const draw = popup(["steam", "menu"]);
    assert.equal(draw().reset.props.disabled, true);
    draw().lists[1].props.onChange({ data: "r1" });
    assert.equal(draw().reset.props.disabled, false);
    answers.capture_shortcut = () => Promise.resolve({ buttons: [] });
    draw().buttons[0].props.onClick();
    assert.equal(draw().reset.props.disabled, true);  // while waiting
    await turn();
    assert.ok(draw().note.text.includes("then let go"));
    draw().reset.props.onClick();
    assert.deepEqual([draw().lists.map((l) => l.props.selectedOption), draw().reset.props.disabled, saved], [["steam", "menu"], true, []]);
    assert.ok(!draw().note.text.includes("then let go"));
});

test("a start by the shortcut sounds and closes the menu, once", () => {
    const tell = (status, shortcut_starts, changes = {}) => watch.stateTold({ status, shortcut_starts, ended: 0, sounds: { start: true },
        close_on_start: true, method: "pw", finished: 0, error: "", error_count: 0, last_file: "", ...changes });
    loadRecordingSounds();
    tell("idle", 0);
    tell("starting", 1);
    tell("recording", 1);
    assert.deepEqual([played, went], [["start.wav"], ["closed"]]);
    tell("idle", 1);
    tell("starting", 1);  // by the record button, which has done both
    tell("idle", 1);
    tell("starting", 2, { sounds: { stop: true, replay: true }, close_on_start: false });
    assert.deepEqual([played, went], [["start.wav"], ["closed"]]);
    watch.stopWatching();
});

test("Steam does not hear STEAM while the shortcut is held, and a moment after", (context) => {
    context.mock.timers.enable({ apis: ["setTimeout"] });
    const heard = [];
    class Source { OnSystemButtonPress(button) { heard.push(button); } }
    const source = new Source();
    globalThis.FocusNavController = { m_rgGamepadInputSources: [{}, source] };
    const held = (shortcut_held) => watch.stateTold({ status: "idle", shortcut_held, shortcut_starts: 1, ended: 0,
        method: "pw", finished: 0, error: "", error_count: 0, last_file: "" });
    held(true);
    source.OnSystemButtonPress("steam");
    held(false);
    source.OnSystemButtonPress("steam");
    // Pressed again before that moment is over.
    held(true);
    context.mock.timers.tick(1000);
    source.OnSystemButtonPress("steam");
    assert.deepEqual(heard, []);
    held(false);
    context.mock.timers.tick(300);
    source.OnSystemButtonPress("steam");
    assert.deepEqual(heard, ["steam"]);
    assert.equal(Object.hasOwn(source, "OnSystemButtonPress"), false);
    // Never told of the letting go: Steam has its button back all the same.
    held(true);
    context.mock.timers.tick(5000);
    source.OnSystemButtonPress("steam");
    assert.deepEqual(heard, ["steam", "steam"]);
    globalThis.FocusNavController = undefined;
    held(true);
    held(false);
    context.mock.timers.tick(300);
});
