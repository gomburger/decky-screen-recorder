// A new version of the plugin: its card, the window with its notes, and handing it to Decky.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, asked } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
let cells = [], at = 0, effects = [];
const cell = (first) => { const i = at++; if (!(i in cells)) cells[i] = first; return i; };
globalThis.SP_REACT = {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    useState: (first) => { const i = cell(first); return [cells[i], (next) => { cells[i] = next; }]; },
    useRef: (current) => cells[cell({ current })],
    useEffect: (run) => effects.push(run), useLayoutEffect: (run) => effects.push(run), useCallback: (fn) => fn,
};
// A window left open by a test that fails does not keep the run going.
const { setInterval } = globalThis;
globalThis.setInterval = (...given) => setInterval(...given).unref();
const shown = [];  // windows, as showModal was given them
const went = [];
globalThis.DFL = {
    findSP: () => null, showModal: (node) => shown.push(node),
    Navigation: { CloseSideMenus: () => went.push("menus"), NavigateToExternalWeb: (url) => went.push(url) },
};

const { UpdateCard, UpdateModal, noteBlock, openUpdate, updateLine } = await import("../../src/update.ts");
const { closePluginPage } = await import("../../src/steam-internals.ts");
const { PluginListIcon, notifyHeader } = await import("../../src/watch.ts");
const { DottedIcon, LineIcon } = await import("../../src/shared.ts");
const { STRINGS } = await import("../../src/strings.ts");

const all = (node) => (Array.isArray(node) ? node.flatMap(all)
    : node && typeof node === "object" ? [node, ...all(node.children ?? [])] : []);
const text = (node) => (Array.isArray(node) ? node.map(text).join("") : typeof node === "string" ? node : node && typeof node === "object" ? text(node.children ?? []) : "");
const state = (update = {}, changes = {}) => ({ replay: { state: "off" }, transfer: null, ...changes,
    update: { installed: "1.2.0", version: "1.2.1", checked: 1, step: "", check_error: "", error: "", busy: false, ...update } });
const NOTES = { version: "1.2.1", notes: "## Fixes\n- One", page: "https://github.com/a" };
const GOT = { error: "", path: "/var/cache/a/b.zip", name: "Screen Recorder", version: "1.2.1", sha256: "ab" };

// The window, drawn again with what it has set each time it is looked at. box: its notes'.
function open(s, props = {}, box = null) {
    cells = [];
    const closed = [];
    const draw = () => { at = 0; effects = []; return all(UpdateModal({ notes: NOTES, s, closeModal: () => { closed.push(1); leave?.(); }, ...props })); };
    let leave;
    const words = draw().find((node) => node.props.className === "sr-notes-text");
    if (box) words.props.ref.current = { closest: () => box };
    const ends = effects.map((run) => run());
    leave = () => ends.forEach((end) => end?.());
    const buttons = () => draw().filter((node) => node.type === "DialogButton");
    return { closed, draw, buttons, leave: () => leave(), said: () => text(draw()), update: () => buttons()[0].props.onClick() };
}

let calls;
beforeEach(() => {
    shown.length = went.length = asked.length = 0;
    for (const name of Object.keys(answers)) delete answers[name];
    calls = [];
    window.DeckyBackend = { call: async (...given) => { calls.push(given); } };
});

test("a version is not broken at its hyphen", () => {
    const line = all(UpdateCard({ s: { update: { installed: "1.3.0-beta.1", version: "1.3.0-beta.2", error: "" } } })).find((node) => node.children?.[0] === "New Version 1.3.0-beta.2");
    assert.deepEqual([line.props.style.whiteSpace, line.props.style.flexWrap], ["nowrap", "wrap"]);
});

test("the card tells the version, and opens its notes", async () => {
    const card = (s) => all(UpdateCard({ s }));
    assert.match(text(card(state())), /New Version 1\.2\.1.*Current: 1\.2\.0/);
    assert.doesNotMatch(text(card(state())), /Couldn't/);
    assert.match(text(card(state({ error: "decky" }))), /Couldn't update/);
    answers.get_update_notes = async () => NOTES;
    const button = card(state({ busy: true })).find((node) => node.type === "DialogButton");
    assert.ok(!button.props.disabled);  // to read, while recording too
    await button.props.onClick();
    await new Promise(setImmediate);
    assert.deepEqual(shown.map((node) => [node.type, node.props.notes]), [[UpdateModal, NOTES]]);
    // Taken back since.
    answers.get_update_notes = async () => ({ version: "", notes: "", page: "" });
    openUpdate(state());
    await new Promise(setImmediate);
    assert.equal(shown.length, 1);
});

test("the button that looks says what was found", () => {
    const said = (update) => updateLine(state({ version: "", ...update }).update);
    assert.deepEqual([said({}), said({ checked: 0 }), said({ version: "1.2.1" }), said({ step: "checking", check_error: "limited" })],
        ["Up to date", "Not checked yet", "New Version 1.2.1", "Checking…"]);
    for (const code of ["unreachable", "limited", "invalid"]) assert.equal(said({ check_error: code }), STRINGS.en[`update.check.${code}`]);
});

test("the window has the notes in focus, or Update where it tells of a failure", () => {
    const window = open(state());
    const nodes = window.draw();
    assert.match(text(nodes.find((node) => node.type === "ScrollPanelGroup")), /Fixes•One/);
    // Its scroll bar, which Steam's own style would hide.
    assert.match(text(nodes.find((node) => node.type === "style")), /\.sr-notes::-webkit-scrollbar \{ display: block !important; width: 4px/);
    // White while up and down scroll them.
    assert.match(text(nodes.find((node) => node.type === "style")), /\.sr-notes:has\(\.gpfocus\)::-webkit-scrollbar-thumb \{ background: #ffffff/);
    const [update, later, page] = window.buttons();
    assert.deepEqual([update, later, page].map(text), ["Update", "Later", "View on GitHub"]);
    const focused = (nodes) => nodes.filter((node) => node.props.autoFocus).map((node) => node.props.className ?? text(node));
    assert.deepEqual(focused(nodes), ["sr-notes-text"]);
    assert.equal(nodes.find((node) => node.props.autoFocus).props.focusable, true);  // from the first
    const failed = open(state(), { error: "decky" });
    assert.deepEqual(focused(failed.draw()), ["Try Again"]);
    failed.leave();
    assert.equal(update.props.disabled, false);
    page.props.onClick();
    assert.deepEqual([went, window.closed.length], [["menus", NOTES.page], 1]);
    // Every kind of note is drawn, a short row of a table too.
    const cell = [{ text: "a", bold: true }];
    assert.equal(text(noteBlock({ kind: "table", rows: [[cell, cell], [cell]] }, 0)), "aaa");
    const picture = noteBlock({ kind: "image", url: "u", alt: "s" }, 0);
    cells = []; at = 0;
    picture.type(picture.props).props.onError();
    at = 0;
    assert.equal(picture.type(picture.props), null);
    window.leave();
});

test("the right stick scrolls the notes while the window is up", (t) => {
    const heard = new Set(), told = [];
    globalThis.SteamClient = { Input: {
        RegisterForControllerAnalogInputMessages: (listen) => { heard.add(listen); return { unregister: () => heard.delete(listen) }; },
        EnableControllerAnalogInputMessages: (on) => told.push(on),
    } };
    t.after(() => { delete globalThis.SteamClient; });
    t.mock.timers.enable({ apis: ["Date"], now: 1000 });
    const push = (y, { after = 2, what = 47, pad = 0 } = {}) => { t.mock.timers.tick(after); heard.forEach((listen) => listen(pad, what, false, 0, y)); };
    const window = open(state());
    assert.deepEqual([heard.size, told], [1, [true]]);
    push(4900);
    push(5000);  // nothing drawn yet to scroll
    let top = 0;  // as the browser has it, in whole pixels
    const box = { scrollHeight: 1270, clientHeight: 250, get scrollTop() { return top; }, set scrollTop(to) { top = Math.round(to); } };
    const of = [];
    window.draw().find((node) => node.props.className === "sr-notes-text").props.ref.current = { closest: (name) => { of.push(name); return box; } };
    push(5000, { after: 300 });  // how far in all, from before: only where it starts from
    assert.equal(top, 0);
    push(5400);
    assert.deepEqual([top, of], [100, [".sr-notes"]]);
    for (let i = 1; i <= 40; i++) push(5400 + i);  // slowly, a quarter of a pixel at a time
    assert.equal(top, 110);
    push(5000, { what: 48 });  // a trackpad, for Steam's keyboard
    assert.equal(top, 110);
    push(5440 - 80);
    assert.equal(top, 90);
    // It went on changing while the stick was let go; and another pad has its own count.
    push(9000, { after: 300 });
    assert.equal(top, 90);
    push(100, { pad: 1 });
    push(140, { pad: 1 });
    assert.equal(top, 100);
    top = 500;  // scrolled by up and down in between
    push(180, { pad: 1 });
    assert.equal(top, 510);
    // Past the end is not gone back through.
    push(180 + 40000, { pad: 1 });
    assert.equal(top, 1020);
    push(180 + 40000 - 40, { pad: 1 });
    assert.equal(top, 1010);
    window.leave();
    assert.deepEqual([heard.size, told], [0, [true, false]]);
});

test("the notes take the focus only where they scroll", () => {
    const seen = new Set();
    let look, ended = 0;
    class ResizeObserver {
        constructor(told) { look = told; }
        observe(element) { seen.add(element); }
        disconnect() { ended += 1; }
    }
    const box = { scrollHeight: 98, clientHeight: 98, closest: () => null, ownerDocument: { defaultView: { ResizeObserver } } };
    const window = open(state(), {}, box);
    const words = () => window.draw().find((node) => node.props.className === "sr-notes-text").props;
    assert.equal(words().focusable, false);
    // A picture came in.
    box.scrollHeight = 400;
    look();
    assert.equal(words().focusable, true);
    assert.deepEqual([...seen], [box, words().ref.current]);
    box.scrollHeight = 98;
    look();
    assert.equal(words().focusable, false);
    window.leave();
    assert.equal(ended, 1);
    // Long from the start.
    const long = open(state(), {}, { ...box, scrollHeight: 1270, clientHeight: 250 });
    assert.equal(long.draw().find((node) => node.props.className === "sr-notes-text").props.focusable, true);
    long.leave();
});

test("notes that all fit hand the focus to the buttons", () => {
    const taken = [];
    const buttons = ["update", "later", "page"].map((name) => ({ querySelector: () => null, focus: () => taken.push(name) }));
    const inNotes = {}, onLater = {};
    let held = null;
    class ResizeObserver { observe() {} disconnect() {} }
    const box = { scrollHeight: 98, clientHeight: 98, contains: (element) => element === inNotes, ownerDocument: { defaultView: { ResizeObserver } },
        closest: () => ({ querySelector: () => held, parentElement: null }) };
    const settle = (window) => {
        window.draw().find((node) => node.props.ref && node.props["flow-children"]).props.ref.current = { querySelectorAll: () => buttons };
        const now = effects;
        now.forEach((run) => run());
    };
    for (const [from, tall, to, busy] of [[null, 98, ["update"]], [inNotes, 98, ["update"]], [onLater, 98, []], [null, 1270, []], [null, 98, ["later"], true], [null, 1270, [], true]]) {
        held = from;
        taken.length = 0;
        const window = open(state({ busy }), {}, { ...box, scrollHeight: tall });
        settle(window);
        assert.deepEqual(taken, to);
        window.leave();
    }
});

test("the window opens where Steam has no such stick", (t) => {
    t.after(() => { delete globalThis.SteamClient; });
    const told = [];
    let gone = 0;
    const listens = () => ({ unregister: () => { gone += 1; } });
    // Steam counts true and false: a false alone would leave it telling.
    for (const Input of [undefined, { EnableControllerAnalogInputMessages: (on) => told.push(on) },
        { RegisterForControllerAnalogInputMessages: listens, EnableControllerAnalogInputMessages: (on) => { if (on) throw new Error("no"); told.push(on); } }]) {
        globalThis.SteamClient = { Input };
        const window = open(state());
        assert.match(window.said(), /One/);
        window.leave();
    }
    assert.deepEqual([told, gone], [[], 1]);
});

test("it cannot be updated over a recording, and says what goes with it", () => {
    for (const [s, said, disabled] of [[state({ busy: true }), "after the recording ends", true], [state({ busy: true }, { transfer: { running: true } }), "copy, move or trim ends", true],
        [state({}, { replay: { state: "on" } }), "clears the replay being recorded", false]]) {
        const window = open(s);
        assert.match(window.said(), new RegExp(said));
        assert.equal(window.buttons()[0].props.disabled, disabled);
        window.update();
        assert.equal(asked.includes("prepare_update"), !disabled);
        window.leave();
    }
});

test("Decky is given the zip once it is checked, and the window goes", async () => {
    const told = [];
    let answer;
    answers.prepare_update = (version) => { told.push(version); return new Promise((resolve) => { answer = resolve; }); };
    const window = open(state());
    const done = window.update();
    assert.match(window.said(), /Getting…/);
    assert.equal(window.buttons()[0].props.disabled, false);  // or the focus would go
    window.update();
    assert.deepEqual(told, ["1.2.1"]);
    answer(GOT);
    await done;
    assert.deepEqual(calls, [["utilities/install_plugin", "file:///var/cache/a/b.zip", "Screen Recorder", "1.2.1", "ab", 2]]);
    assert.deepEqual([window.closed.length, shown.length, asked.includes("hand_over_update")], [1, 0, false]);
});

test("closed while it is downloaded, Decky is not asked", async () => {
    let answer;
    answers.prepare_update = () => new Promise((resolve) => { answer = resolve; });
    const window = open(state());
    const done = window.update();
    window.buttons()[1].props.onClick();
    answer(GOT);
    await done;
    assert.deepEqual([calls, shown.length], [[], 0]);
});

test("why it was not updated is said, and it can be tried again", async () => {
    let window = open(state());
    for (const code of ["unreachable", "limited", "invalid", "space"]) {
        answers.prepare_update = async () => ({ error: code });
        await window.update();
        assert.ok(window.said().includes(STRINGS.en[`update.err.${code}`]), code);
        assert.equal(text(window.buttons()[0]), "Try Again");
    }
    answers.prepare_update = async () => { throw new Error("no answer"); };
    await window.update();
    assert.ok(window.said().includes(STRINGS.en["update.err.unknown"]));
    // A recording begun meanwhile is why it cannot be tried again.
    window.leave();
    const busy = open(state({ busy: true }), { error: "decky" });
    assert.match(busy.said(), /after the recording ends/);
    assert.doesNotMatch(busy.said(), /Downloads/);
    busy.leave();
    // Begun just now: as if it had been so when the window opened.
    window = open(state());
    answers.prepare_update = async () => ({ error: "busy" });
    answers.get_state = async () => state({ busy: true });
    answers.get_state = async () => state({ busy: true });
    await window.update();
    assert.match(window.said(), /after the recording ends/);
    assert.equal(window.buttons()[0].props.disabled, true);
    assert.deepEqual([calls, window.closed], [[], []]);
    window.leave();
});

test("another version than the one read about shows its own notes first", async () => {
    answers.prepare_update = async () => ({ error: "changed" });
    answers.get_update_notes = async () => ({ ...NOTES, version: "1.2.2", notes: "Other" });
    const window = open(state());
    await window.update();
    assert.match(window.said(), /New Version 1\.2\.2.*Other.*newer version is out/s);
    assert.equal(text(window.buttons()[0]), "Update");
    const told = [];
    answers.prepare_update = async (version) => { told.push(version); return { error: "changed" }; };
    answers.get_update_notes = async () => ({ version: "", notes: "", page: "" });
    await window.update();
    assert.deepEqual(told, ["1.2.2"]);
    assert.match(window.said(), /New Version 1\.2\.2.*no longer available/s);
    assert.deepEqual(calls, []);
    window.leave();
});

test("where Decky cannot be asked, the zip is the user's and the window says so", async () => {
    answers.prepare_update = async () => GOT;
    const failing = async () => { throw new Error("no such route"); };
    for (const [decky, path, error] of [[undefined, "/home/a/Downloads/b.zip", "decky"], [{}, "", "nowhere"], [{ call: failing }, "/home/a/Downloads/b.zip", "decky"], [{ call: failing }, null, "nowhere"]]) {
        window.DeckyBackend = decky;
        shown.length = 0;
        answers.hand_over_update = async () => { if (path === null) throw new Error("no answer"); return { path }; };
        const view = open(state());
        await view.update();
        assert.deepEqual([view.closed.length, shown.map((node) => node.props.error)], [1, [error]]);
        const again = open(state(), shown[0].props);
        assert.ok(again.said().includes(STRINGS.en[`update.err.${error}`]));
        again.leave();
    }
});

test("Decky's list has a dot while there is a new version", () => {
    const icon = () => { cells = []; at = 0; effects = []; return all(PluginListIcon()).find((node) => [LineIcon, DottedIcon].includes(node.type)); };
    const kinds = [];
    // An answer, an event, and the plugin going.
    for (const told of [{ seq: 1, ...state() }, { seq: 2, update: "" }, { seq: 3, update: "1.2.1" }, { seq: 2, update: "" }, null]) {
        notifyHeader(told);
        kinds.push(icon().type === DottedIcon);
    }
    assert.deepEqual(kinds, [true, false, true, true, false]);
    notifyHeader({ seq: 4, update: "1.2.1" });
    assert.deepEqual([icon().props.label, icon().props.color, icon().props.size], ["New Version 1.2.1", "#1a9fff", "1em"]);
    // One already drawn hears of it.
    const heard = icon() && cells;
    const leave = effects[0]();
    notifyHeader({ seq: 5, update: "" });
    assert.equal(heard[0], "");
    leave();
    notifyHeader({ seq: 6, update: "1.2.1" });
    assert.equal(heard[0], "");
    notifyHeader({ seq: 7, update: "" });
});

test("the old version's page does not stay open", () => {
    let closed = 0;
    const decky = (name) => ({ deckyState: { publicState: () => ({ activePlugin: name ? { name } : null }), closeActivePlugin: () => closed++ } });
    for (const loader of [decky("Other"), decky(null), {}, undefined, { deckyState: {} }]) {
        window.DeckyPluginLoader = loader;
        closePluginPage("Screen Recorder");
    }
    assert.equal(closed, 0);
    window.DeckyPluginLoader = decky("Screen Recorder");
    closePluginPage("Screen Recorder");
    assert.equal(closed, 1);
});
