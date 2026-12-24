// The recording shortcut: its popup, what it warns about, and what its press does here.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, asked } from "./support/fake-decky-api.mjs";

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
    useEffect: () => {},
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
const { ShortcutModal, openShortcut, shortcutLabel, steamUse } = await import("../../src/shortcut.ts");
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
        const note = nodes.find((n) => n.props?.style?.minHeight === "32px");
        return { lists: nodes.filter((n) => n.type === "Dropdown"), buttons: nodes.filter((n) => n.type === "DialogButton"), text: JSON.stringify(nodes[0]),
            note: { text: JSON.stringify(note), glyphs: all(note).filter((n) => n.type === ButtonGlyph).map((n) => n.props.name) } };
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

test("a start by the shortcut sounds and closes the menu, once", () => {
    const tell = (status, shortcut_starts, changes = {}) => watch.stateTold({ status, shortcut_starts, ended: 0, sounds: { start: true },
        close_on_start: true, compare_step: "", method: "pw", finished: 0, error: "", error_count: 0, last_file: "", ...changes });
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
        compare_step: "", method: "pw", finished: 0, error: "", error_count: 0, last_file: "" });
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
