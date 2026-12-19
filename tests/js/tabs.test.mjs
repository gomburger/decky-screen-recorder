// The panel's tabs: what each holds, and how they are changed.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, asked, toasts } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
// Hooks enough to draw the panel again with what it has set. Effects run as asked for.
let cells = [], at = 0, effects = [], layoutEffects = [];
const cell = (first) => { const i = at++; if (!(i in cells)) cells[i] = typeof first === "function" ? first() : first; return i; };
globalThis.SP_REACT = {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    useState: (first) => {
        const i = cell(first);
        return [cells[i], (next) => { cells[i] = typeof next === "function" ? next(cells[i]) : next; }];
    },
    useRef: (current) => cells[cell({ current })],
    useCallback: (fn) => fn,
    useEffect: (run) => effects.push(run),
    useLayoutEffect: (run) => layoutEffects.push(run),
};
globalThis.DFL = { findSP: () => null };
const stored = {};
globalThis.localStorage = { getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; } };

const { ButtonGlyph } = await import("../../src/shared.ts");
const focus = await import("../../src/focus.ts");
const { App } = await import("../../src/panel.ts");
const { openRemoveDrive } = await import("../../src/player.ts");
const { TAB_FOLD_PX, TAB_GAP_FOLD_PX, TABS, TabPage, TabRow, foldTabs, shownTabs, useTab } = await import("../../src/tabs.ts");
const { rememberState } = await import("../../src/watch.ts");

const all = (node) => (Array.isArray(node) ? node.flatMap(all)
    : node && typeof node === "object" ? [node, ...all(node.children ?? []), ...all(node.props.children ?? [])] : []);
const state = (changes = {}, prefs = {}) => ({
    status: "idle", capturing: false, elapsed: 0, error: "", compare_step: "", original_color: "pale", planes_usable: true,
    hdr_settings: true, buttons: ["steam", "menu"], preview_kbps: { 800: 1, 1080: 1 }, max_heights: [0, 720], audio_codecs: ["aac", "opus"], audio_kbps_choices: [128, 160], output_dir: "/v",
    output_dir_custom: true, free_gb: 1, latest_file: "/v/a.mp4", recordings: 512, recordings_bytes: 10.9 * 1024 ** 3, transfer: null,
    prefs: { method: "kms", original_colors: "auto", quality: "custom", custom_mbps: 10, max_height: 0, fps: 60, hdr_paper_white: 203,
        audio_codec: "aac", audio_kbps: 160, mic: false, mic_mode: "mix", shortcut: true, shortcut_buttons: ["steam", "menu"], tools: true, ...prefs },
    ...changes });
// The status card, which is the record button, drawn.
const recordCard = (nodes) => {
    const card = nodes.find((node) => node.type?.name === "RecordCard");
    return card && card.type(card.props);
};
const slots = (tab, given) => {
    stored["screen-recorder.tab"] = tab;
    cells = []; at = 0;
    rememberState(given);
    const nodes = all(App());
    const named = nodes.filter((node) => node.type === focus.Slot);
    return { ids: named.map((node) => node.props.id).slice(1), nodes, named };
};

beforeEach(() => { cells = []; at = 0; effects = []; layoutEffects = []; });

test("each tab has its own controls, in order", () => {
    assert.deepEqual(slots("display", state()).ids, ["method", "original", "quality", "customMbps", "maxHeight", "fps", "hdrPeak", "hdrPaperWhite"]);
    assert.deepEqual(slots("audio", state()).ids, ["audioCodec", "audioKbps", "mic", "micMono", "micMode"]);
    assert.deepEqual(slots("options", state()).ids, ["closeOnStart", "sounds", "savedToast", "shortcut", "shortcutButtons", "tools"]);
    const buttons = slots("tools", state()).nodes.filter((node) => node.type === "ButtonItem");
    assert.deepEqual(buttons.map((node) => node.children[0].children?.[0] ?? node.children[0]), ["Show Color Test Pattern", "Compare PipeWire and KMS", "View Log"]);
    assert.deepEqual(slots("saved", state()).ids, ["last", "recordings", "change"]);
    // The first where none, or one no longer there, is kept.
    assert.equal(slots("gone", state()).ids[0], "method");
});

test("the tools are there only when asked for", () => {
    const row = ({ nodes }) => nodes.find((node) => node.type === TabRow).props;
    const on = row(slots("tools", state()));
    assert.deepEqual([on.tabs, on.tab], [TABS, "tools"]);
    const off = slots("tools", state({}, { tools: false }));
    assert.deepEqual(row(off).tabs, ["display", "audio", "options", "saved"]);
    assert.equal(row(off).tab, "display");
    assert.equal(off.ids[0], "method");
});

test("L1 and R1 are shown at the ends while the tools are not", () => {
    const row = (tools) => {
        cells = []; at = 0;
        return all(TabRow({ tabs: shownTabs(tools), tab: "display", onTab() {} }))
            .filter((node) => node.props.role === "tab" || node.type === ButtonGlyph).map((node) => node.props.name ?? node.props.key);
    };
    assert.deepEqual(row(false), ["l1", "display", "audio", "options", "saved", "r1"]);
    assert.deepEqual(row(true), TABS);
});

test("the last recording, the list and the save folder are buttons that tell what they are", () => {
    const saved = (changes) => {
        const { ids, nodes, named } = slots("saved", state(changes));
        const told = nodes.filter((node) => node.props.name && "side" in node.props || ["last", "recordings"].includes(node.props.icon));
        return { ids, named, told: told.map((node) => [node.props.name, node.props.side, node.children[0], node.props.icon]) };
    };
    const last = ["Last Recording", undefined, "2026-12-15 01:42:23 · KMS", "last"];
    const list = ["Recordings", undefined, "512 saved · 10.9 GB", "recordings"];
    const changes = { latest_file: "/v/Recording_20261215-014223_kms.mp4" };
    const idle = saved(changes);
    assert.deepEqual(idle.told, [last, list, ["Save Folder", "1 GB free", "/v", "folder"]]);
    const press = ({ named }) => {
        const slot = named.at(-1);
        asked.length = 0;
        slot.children[0].props.onClick();
        return [slot.props.menu, [...asked]];
    };
    assert.deepEqual(press(idle), [true, ["list_drives"]]);
    // Looks the same, but a press does nothing, while something runs.
    for (const busy of [{ status: "recording", capturing: true, size: [1, 1] }, { compare_step: "pw" }]) {
        const shown = saved({ ...changes, ...busy });
        assert.deepEqual([shown.ids, shown.told], [idle.ids, idle.told]);
        assert.deepEqual(press(shown), [false, []]);
    }
    // Its drive is out, or not mounted yet: no free space or recordings to tell of.
    const away = saved({ latest_file: "", recordings: 0, recordings_bytes: 0, free_gb: null, output_removable: true });
    assert.deepEqual(away.told, [["Recordings", undefined, "Not mounted", "recordings"], ["Save Folder", "Not mounted", "/v", "folder"]]);
    assert.equal(saved({ ...changes, free_gb: null }).told.at(-1)[1], "");
    const none = saved({ latest_file: "", recordings: 0, recordings_bytes: 0 });
    assert.deepEqual(none.ids, ["recordings", "change"]);
    assert.equal(none.told[0][2], "No recordings");
});

test("the shortcut's buttons can be chosen while it is off", () => {
    const { ids, named } = slots("options", state({}, { shortcut: false }));
    assert.equal(ids.at(-2), "shortcutButtons");
    assert.equal(!!named.at(-2).children[0].props.disabled, false);
    // Its note shows STEAM and ⋯ as their pictures.
    const note = all(named.at(-3).children[0].props.description).filter((node) => node.type === ButtonGlyph);
    assert.deepEqual(note.map((node) => [node.props.name, node.props.inline]), [["steam", true], ["qam", true]]);
    // Not where they cannot be read.
    assert.deepEqual(slots("options", state({ buttons: [] })).ids, ["closeOnStart", "sounds", "savedToast", "tools"]);
});

test("the microphone's options are there without it, but off", () => {
    // After the record button, the codec and the bit rate, which are for the game sound too.
    const off = (given) => slots("audio", given).named.slice(3).map((node) => !!node.children[0].props.disabled);
    assert.deepEqual(off(state()), [false, true, true]);
    assert.deepEqual(off(state({}, { mic: true })), [false, false, false]);
    assert.deepEqual(off(state({ status: "recording", capturing: true, size: [1, 1] }, { mic: true })), [true, true, true]);
});

test("the record button and an error stay over any tab", () => {
    for (const tab of TABS) {
        const { nodes, named } = slots(tab, state({ error: "drive_removed", output_removable: true }));
        assert.equal(named[0].props.id, "toggle");
        const row = nodes.findIndex((node) => node.type === TabRow);
        assert.ok(nodes.findIndex((node) => node.type?.name === "RecordCard") < row);
        assert.equal(recordCard(nodes).props.className, "sr-record-card");
        // Nothing over it: the card is the first of what is pinned.
        const card = nodes.find((node) => node.type?.name === "RecordCard");
        assert.equal(card.type(card.props).props.className, "sr-record-card");
        assert.equal(recordCard(nodes).props.style.marginTop, undefined);
        assert.equal(recordCard(nodes).props.style.paddingTop, undefined);
        // The error stands apart from the card.
        const error = all(nodes.slice(0, row)).find((node) => node.props?.className === "sr-error");
        assert.equal(error.props.style.paddingTop, "8px");
        // Mount Again and Dismiss: the card is the record button.
        assert.equal(nodes.slice(0, row).filter((node) => node.type === "ButtonItem").length, 2);
    }
});

test("the record card's icon is what a press does, and it does nothing without one", () => {
    const icon = (changes) => {
        const card = recordCard(slots("saved", state(changes)).nodes);
        // Always focusable, with something to do on a press, so focus on it keeps its light.
        assert.equal(card.props.focusable, true);
        assert.equal(typeof card.props.onActivate, "function");
        assert.equal(typeof card.props.onClick, "function");
        // The shutter's middle is a dot, the stop sign's a square; faint while a press does nothing.
        const holder = all(card).find((node) => node.children?.[0]?.props?.shapes);
        const sign = holder ? { circle: "shutter", rect: "square" }[holder.children[0].props.shapes[1][0]] + (holder.props.style.opacity < 1 ? ", faint" : "") : "";
        return [card.props["data-action"], !card.props.onOKActionDescription, sign];
    };
    const size = [1, 1];
    assert.deepEqual(icon(), ["start", false, "shutter"]);
    assert.deepEqual(icon({ status: "starting" }), ["", true, "shutter, faint"]);
    assert.deepEqual(icon({ status: "starting", capturing: true, size }), ["", true, "square, faint"]);
    assert.deepEqual(icon({ status: "recording", capturing: true, size }), ["stop", false, "square"]);
    assert.deepEqual(icon({ status: "saving" }), ["", true, "square, faint"]);
    assert.deepEqual(icon({ compare_step: "pw" }), ["", true, ""]);
    // A press does something only with a sign that says what.
    const presses = (changes) => {
        const card = slots("saved", state(changes)).nodes.find((node) => node.type?.name === "RecordCard");
        let pressed = 0;
        const drawn = card.type({ ...card.props, onPress: () => pressed++ });
        drawn.props.onActivate();
        drawn.props.onClick();
        return pressed;
    };
    assert.equal(presses(), 2);
    // Never lower than when ready: border, padding, the title's line and the note's;
    // folded, as low as one line of the timer.
    const ready = recordCard(slots("saved", state()).nodes);
    const title = all(ready).find((node) => node.children?.[0] === "Start Recording");
    const lowest = `calc(${2 + 10 + parseInt(title.props.style.lineHeight) + 16 + 10 + 2}px - ${64 - (2 + 6 + 26 + 6 + 2)}px * var(--sr-card-fold, 0))`;
    assert.equal(ready.props.style.minHeight, lowest);
    for (const status of ["starting", "saving"]) assert.equal(recordCard(slots("saved", state({ status })).nodes).props.style.minHeight, lowest);
    assert.equal(presses({ status: "starting" }), 0);
    // Blue while ready and starting, red while recording and saving; focus edges in
    // the same tones.
    const tone = (changes) => { const { background, "--sr-edge": edge } = recordCard(slots("saved", state(changes)).nodes).props.style; return [background, edge]; };
    assert.deepEqual([tone(), tone({ status: "starting" }), tone({ status: "recording", capturing: true, size: [1, 1] }), tone({ status: "saving" })], [
        ["rgba(26, 159, 255, 0.14)", "#66c0f4"], ["rgba(26, 159, 255, 0.14)", "#66c0f4"],
        ["rgba(255, 107, 107, 0.15)", "#ff8a8a"], ["rgba(255, 107, 107, 0.15)", "#ff8a8a"]]);
    // The focus edge breathes, with no glow around it.
    const sheet = all(recordCard(slots("saved", state()).nodes)).find((node) => node.type === "style").children[0];
    assert.match(sheet, /\.gpfocus \{ border-color: var\(--sr-edge\); animation: sr-record-card-breathe/);
    assert.doesNotMatch(sheet, /box-shadow/);
    assert.equal(presses({ status: "saving" }), 0);
    // Ready, it says what a press does and how it would record; then what it records.
    const text = (changes) => {
        const card = recordCard(slots("saved", state(changes)).nodes);
        return all(card).filter((node) => node.type !== "style").flatMap((node) => node.children).filter((child) => typeof child === "string");
    };
    assert.deepEqual(text().slice(0, 2), ["Start Recording", "Ready · KMS · 60 FPS"]);
    // While recording the timer stands for the title, over the notes, with nothing
    // beside them: next to them it wrapped 1920x1080's line.
    const recording = { status: "recording", capturing: true, size: [1920, 1080], fps: 60, kbps: 12000, elapsed: 9 };
    assert.deepEqual(text(recording).slice(0, 2), ["00:09", "1920x1080 · 12 Mbps"]);
    const beside = recordCard(slots("saved", state(recording)).nodes).children.filter((node) => node && node.type !== "style");
    assert.equal(beside.length, 2);  // the sign, and the lines
    assert.equal(recordCard(slots("saved", state({ status: "recording", capturing: true, size })).nodes).props.onOKActionDescription, "Stop and Save");
});

test("the record card folds to one line as the pinned panel scrolls, and the room under it grows as much", async () => {
    const { foldRecordCard } = await import("../../src/panel.ts");
    const fold = (title, notes, scrollTop) => {
        const set = {};
        // The box keeps the height it was given, as its scrollHeight does: only what is in it counts.
        const box = { scrollHeight: 32, offsetHeight: 32, firstElementChild: { offsetHeight: notes } };
        const card = { querySelector: (name) => ({ ".sr-record-title": { offsetHeight: title }, ".sr-record-notes": box })[name] };
        foldRecordCard({ querySelector: () => card, parentElement: { style: { setProperty: (name, value) => { set[name] = value; } } } }, scrollTop);
        return set;
    };
    // Ready: 64 px to 42, the note going as the card does.
    assert.deepEqual(fold(24, 16, 0), { "--sr-card-fold": "0", "--sr-card-height": "64px", "--sr-card-cut": "0px", "--sr-notes-height": "16px" });
    assert.deepEqual(fold(24, 16, 11), { "--sr-card-fold": "0.5", "--sr-card-height": "53px", "--sr-card-cut": "11px", "--sr-notes-height": "8px" });
    assert.deepEqual(fold(24, 16, 300), { "--sr-card-fold": "1", "--sr-card-height": "42px", "--sr-card-cut": "22px", "--sr-notes-height": "0px" });
    // Recording: the timer and two notes, 82 px.
    assert.equal(fold(26, 32, 0)["--sr-card-height"], "82px");
    assert.equal(fold(26, 32, 300)["--sr-card-cut"], "40px");
    // Starting, with no notes after the 16 px of ready: only the sign and the title.
    assert.deepEqual(fold(24, 0, 0), { "--sr-card-fold": "0", "--sr-card-height": "64px", "--sr-card-cut": "0px", "--sr-notes-height": "0px" });
    // The notes are measured inside their box.
    const notes = all(recordCard(slots("saved", state()).nodes)).find((node) => node.props?.className === "sr-record-notes");
    assert.equal(notes.children.length, 1);
    assert.equal(notes.children[0].props.className, undefined);
    // Not drawn yet: nothing is set.
    foldRecordCard(null, 10);
    // The card uses them; the room under it, which is not pinned, grows by the cut.
    const card = recordCard(slots("saved", state()).nodes);
    assert.equal(card.props.style.height, "var(--sr-card-height, auto)");
    const sheet = all(card).find((node) => node.type === "style").children[0];
    assert.match(sheet, /\.sr-record-notes \{ overflow: hidden; height: var\(--sr-notes-height, auto\); opacity: calc\(1 - var\(--sr-card-fold, 0\)\); \}/);
    assert.match(sheet, /\.sr-record-icon svg \{ width: calc\(30px - 10px \* var\(--sr-card-fold, 0\)\);/);
    const room = slots("saved", state()).nodes.find((node) => node.props?.className === "sr-card-room");
    assert.equal(room.props.style.height, "calc(24px + var(--sr-card-cut, 0px))");
    // Under the page, the room a short one needs to fold all of it (set by the panel).
    const { nodes } = slots("saved", state());
    const under = nodes.findIndex((node) => node.props?.className === "sr-page-room");
    assert.ok(under > nodes.findIndex((node) => node.type === TabPage));
    assert.equal(nodes[under].props.style.height, "var(--sr-page-room, 0px)");
    // The pinned block has no shadow of its own; the tabs pinned under it bring one.
    assert.equal(focus.pinnedTopStyle(50).boxShadow, undefined);
});

test("focus on a tab shows it, though not as the panel comes up", (context) => {
    context.mock.timers.enable({ apis: ["Date"], now: 1000000 });
    const chosen = [];
    const draw = () => {
        at = 0;
        return all(TabRow({ tabs: TABS, tab: "display", onTab: (id) => chosen.push(id) })).filter((node) => node.props.role === "tab");
    };
    const tabs = draw();
    assert.deepEqual(tabs.map((node) => node.props.preferredFocus), [true, false, false, false, false]);
    tabs[3].props.onGamepadFocus();
    context.mock.timers.tick(400);
    focus.notePanelShown();  // back from a menu
    tabs[3].props.onGamepadFocus();
    assert.deepEqual(chosen, []);
    tabs[1].props.onActivate();
    context.mock.timers.tick(400);
    draw()[2].props.onGamepadFocus();
    assert.deepEqual(chosen, ["audio", "options"]);
});

test("a drive is removed from the Saved tab, while nothing uses it", () => {
    const eject = (changes) => slots("saved", state(changes)).named.find((node) => node.props.id === "eject");
    assert.equal(eject({}), undefined);
    const button = (changes) => eject({ drives_mounted: true, ...changes }).children[0];
    assert.equal(button({}).props.disabled, false);
    asked.length = 0;
    button({}).props.onClick();
    assert.deepEqual(asked, ["removable_drives"]);
    for (const busy of [{ status: "saving" }, { compare_step: "pw" },
        { transfer: { running: true, mode: "copy", total: 1, index: 1, percent: 0 } }]) assert.equal(button(busy).props.disabled, true);
});

test("the focus goes to the save folder as the last drive's button goes", () => {
    for (const [focused, moved] of [[null, ["change"]], [{}, []]]) {
        const taken = [];
        stored["screen-recorder.tab"] = "saved";
        cells = [];
        focus.ScrollPanel().props.ref(Object.assign(new EventTarget(), { ownerDocument: { querySelector: () => focused } }));
        const draw = (mounted) => {
            at = 0; effects = [];
            rememberState(state({ drives_mounted: mounted }));
            if (cells.length) cells[0] = state({ drives_mounted: mounted });
            const nodes = all(App());
            nodes.filter((node) => node.type === focus.Slot).forEach((node) =>
                focus.Slot(node.props).props.ref({ focus: () => taken.push(node.props.id) }));
            return effects.find((run) => /hadDrives/.test(run));
        };
        draw(false)();
        draw(true)();
        assert.deepEqual(taken, []);
        draw(false)();
        assert.deepEqual(taken, moved);
    }
    focus.ScrollPanel().props.ref(null);
});

test("up and down in the recordings list keep to the column", async () => {
    const { openRecordings } = await import("../../src/recordings.ts");
    const opened = [];
    globalThis.DFL.showModal = (node) => opened.push(node);
    const items = Array.from({ length: 250 }, (_, i) => ({ name: `r${i}.mp4`, size: 1, mtime: i }));
    answers.list_recordings = () => Promise.resolve({ items, recovering: [], base_url: "" });
    openRecordings();
    await new Promise(setImmediate);
    cells = []; at = 0;
    const nodes = all(opened[0].type({ ...opened[0].props, closeModal() {} }));
    const rows = nodes.filter((node) => node.type === "Focusable" && node.props["flow-children"] === "row" && node.props.style?.gap);
    // The cards' rows in threes, and the page buttons under them.
    assert.equal(rows.length, 33 + 1);
    for (const row of rows) assert.equal(row.props.navEntryPreferPosition, 2);
    delete answers.list_recordings;
});

test("a drive is named before it is removed, and how it ended is told", async () => {
    const opened = [];
    globalThis.DFL.showModal = (node) => opened.push(node);
    const drives = [{ disk: "sda", kind: "usb", name: "STICK", free: 1024 ** 3, games: false },
        { disk: "mmcblk0", kind: "sd", name: "CARD", free: null, games: true }];
    answers.removable_drives = () => Promise.resolve(drives);
    let answer;
    answers.remove_drive = () => new Promise((resolve) => { answer = resolve; });
    await openRemoveDrive(() => {});
    cells = [];
    const draw = () => { at = 0; effects = []; return all(opened[0].type({ ...opened[0].props, closeModal() {} })); };
    const buttons = () => draw().filter((node) => node.props.drive).map(({ props }) => [props.drive.name, props.side, props.disabled]);
    const says = (text) => draw().some((node) => node.children?.[0] === text);
    const press = () => draw().find((node) => node.props.drive).props.onClick();
    const answered = async (error) => { answer({ error }); await new Promise(setImmediate); };
    assert.deepEqual(buttons(), [["STICK", "1.0 GB free", false], ["CARD", "", false]]);
    assert.ok(says("Steam games are on CARD. They cannot run until it is connected again"));
    press();
    assert.deepEqual(buttons(), [["STICK", "Removing…", true], ["CARD", "", true]]);
    await answered("busy");
    assert.ok(says("STICK is in use by another program. Close it and try again"));
    press();
    await answered("");
    assert.ok(says("You can pull out STICK now"));
    assert.deepEqual(buttons(), []);
    // Closed while it is removed: told by a toast.
    cells = []; toasts.length = 0;
    press();
    const leave = effects.map((run) => run()).filter((undo) => typeof undo === "function");
    leave.forEach((undo) => undo());
    await answered("");
    assert.deepEqual(toasts, [{ title: "Safely Remove Drive", body: "You can pull out STICK now" }]);
    delete answers.removable_drives;
    delete answers.remove_drive;
});

test("L1 and R1 go to the next tab, up to the ends", () => {
    // As the microphone's tab was stored before it became the audio tab.
    stored["screen-recorder.tab"] = "mic";
    const panel = new EventTarget();
    focus.ScrollPanel().props.ref(panel);
    const focused = [], sounds = [];
    globalThis.SteamUIStore = { GamepadUIAudio: { PlayNavSound: (sound) => sounds.push(sound) } };
    const refs = () => all(TabRow({ tabs: TABS, tab: "audio", onTab() {} })).filter((node) => node.props.role === "tab");
    refs().forEach((node) => node.props.ref({ focus: () => focused.push(node.props.key) }));
    cells = [];
    let remove = () => {}, shown = TABS;
    const draw = () => { remove(); at = 0; effects = []; const [tab] = useTab(shown); remove = effects[0](); return tab; };
    const press = (button) => {
        const event = new CustomEvent("vgp_onbuttondown", { detail: { button }, cancelable: true });
        panel.dispatchEvent(event);
        return [draw(), event.defaultPrevented];
    };
    assert.equal(draw(), "audio");
    assert.deepEqual(press(5), ["display", true]);
    assert.deepEqual(press(5), ["display", true]);
    assert.deepEqual(press(1), ["display", false]);
    for (const tab of ["audio", "options", "tools", "saved", "saved"]) assert.deepEqual(press(6), [tab, true]);
    assert.deepEqual(focused, ["display", "audio", "options", "tools", "saved"]);
    assert.equal(stored["screen-recorder.tab"], "saved");
    assert.deepEqual(sounds, [20, 25, 20, 20, 20, 20, 25]);
    delete globalThis.SteamUIStore;
    assert.deepEqual(press(5), ["tools", true]);
    // Off, the tools are passed by, and not shown either.
    shown = shownTabs(false);
    assert.equal(draw(), "display");
    for (const tab of ["audio", "options", "saved", "saved"]) assert.deepEqual(press(6), [tab, true]);
    remove();
    assert.deepEqual(press(5)[0], "saved");
    focus.ScrollPanel().props.ref(null);
});

test("the focus goes with a tab that went", () => {
    stored["screen-recorder.tab"] = "tools";
    const focused = [];
    let focus_there = false;
    const panel = new EventTarget();
    panel.ownerDocument = { querySelector: (name) => (name === ".gpfocus" && focus_there ? {} : null) };
    focus.ScrollPanel().props.ref(panel);
    all(TabRow({ tabs: TABS, tab: "tools", onTab() {} })).filter((node) => node.props.role === "tab")
        .forEach((node) => node.props.ref({ focus: () => focused.push(node.props.key) }));
    const draw = (tools) => { at = 0; effects = []; const [tab] = useTab(shownTabs(tools)); effects[1](); return tab; };
    // Steam has yet to place it as the panel comes up.
    cells = [];
    assert.equal(draw(false), "display");
    assert.deepEqual(focused, []);
    cells = [];
    assert.equal(draw(true), "tools");
    assert.equal(draw(false), "display");
    assert.deepEqual(focused, ["display"]);
    // Left alone where it is somewhere.
    cells = [];
    draw(true);
    focus_there = true;
    draw(false);
    assert.deepEqual(focused, ["display"]);
    focus.ScrollPanel().props.ref(null);
});

test("a tab's contents come in from its side, only as the tab changes", () => {
    const moved = [];
    const draw = (tab) => {
        at = 0; layoutEffects = [];
        const page = TabPage({ tab, children: "rows" });
        assert.equal(page.props.className, "sr-tab-page");
        assert.equal(page.children[0].props.key, tab);
        page.children[0].props.ref.current = { animate: ([from, to], { duration }) => moved.push([from.transform, from.opacity, to.transform, duration]) };
        layoutEffects[0]();
    };
    draw("audio");
    draw("audio");
    assert.deepEqual(moved, []);
    draw("saved");
    draw("options");
    assert.deepEqual(moved, [["translateX(40%)", 0, "none", 320], ["translateX(-40%)", 0, "none", 320]]);
});

test("a row touched pins the tabs, recording or not", () => {
    const page = (given) => slots("display", given).nodes.find((node) => node.type === TabPage);
    assert.equal(page(state()).props.onTap, undefined);
    // The pin offset is measured once the panel is drawn; then a touch scrolls.
    cells = []; at = 0;
    rememberState(state());
    App();
    const measured = cells.findIndex((value) => value === null);
    cells[measured] = 50;
    at = 0;
    const onTap = all(App()).find((node) => node.type === TabPage).props.onTap;
    assert.equal(typeof onTap, "function");
    assert.equal(TabPage({ tab: "display", onTap, children: "rows" }).props.onPointerUp, onTap);
    // While recording too: the card stays over them, folded.
    cells[cells.findIndex((value) => value?.status === "idle")] = state({ capturing: true, status: "recording", size: [1, 1] });
    at = 0;
    assert.equal(typeof all(App()).find((node) => node.type === TabPage).props.onTap, "function");
});

test("the tabs are not scrolled to where a short page already ends", () => {
    // The Saved tab's page ends 59 px down, short of where the tabs pin (120 px): the
    // room under the card ends at 224 px in the page, and they stay at 50 + 42 + 12.
    const scrolled = [];
    const scroller = { scrollTop: 0, scrollHeight: 559, clientHeight: 500, getBoundingClientRect: () => ({ top: 0 }),
        scrollTo: (to) => scrolled.push(to.top) };
    const view = { getComputedStyle: (node) => ({ overflowY: node === scroller ? "auto" : "visible" }) };
    const top = { ownerDocument: { defaultView: view }, parentElement: scroller };
    const room = { getBoundingClientRect: () => ({ bottom: 224 - scroller.scrollTop }) };
    cells = []; at = 0;
    rememberState(state());
    App();
    cells[cells.findIndex((value) => value === null)] = 50;
    // The pinned block, the tabs, and the room under the card, in that order.
    const refs = cells.filter((value) => typeof value === "object" && value !== null && value.current === null);
    refs[0].current = top;
    refs[2].current = room;
    at = 0;
    const pin = all(App()).find((node) => node.type === TabPage).props.onTap;
    pin();
    assert.deepEqual(scrolled, [59]);
    // Down there already: a scroll that went on would end where a longer page is put in.
    scroller.scrollTop = 58.67;
    pin();
    assert.deepEqual(scrolled, [59]);
});

test("focus coming up to the tabs unfolds their names, a touch below them does not", () => {
    // A long page: the tabs pin at 120 px, and 30 px further down their names have folded.
    const scrolled = [];
    const scroller = { scrollTop: 150, scrollHeight: 2000, clientHeight: 500, getBoundingClientRect: () => ({ top: 0 }),
        scrollTo: (to) => scrolled.push(to.top) };
    const view = { getComputedStyle: (node) => ({ overflowY: node === scroller ? "auto" : "visible" }) };
    const top = { ownerDocument: { defaultView: view }, parentElement: scroller };
    const room = { getBoundingClientRect: () => ({ bottom: 224 - scroller.scrollTop }) };
    cells = []; at = 0;
    rememberState(state());
    App();
    cells[cells.findIndex((value) => value === null)] = 50;
    const refs = cells.filter((value) => typeof value === "object" && value !== null && value.current === null);
    refs[0].current = top;
    refs[2].current = room;
    at = 0;
    const nodes = all(App());
    nodes.find((node) => node.type === TabPage).props.onTap();
    assert.deepEqual(scrolled, []);
    nodes.find((node) => node.type === TabRow).props.pin();
    assert.deepEqual(scrolled, [120]);
    // Where they pin, names shown: nothing to do.
    scroller.scrollTop = 120;
    nodes.find((node) => node.type === TabRow).props.pin();
    assert.deepEqual(scrolled, [120]);
});

test("another tab from further down starts its page at once, ending a smooth scroll begun", () => {
    // L1 focuses the new tab first, and its unfolding starts Steam's smooth scroll up:
    // a scroll that is not smooth ends it (Steam's own scrollTo on the scroller).
    const scrolled = [];
    const scroller = { scrollTop: 300, scrollHeight: 2000, clientHeight: 500, getBoundingClientRect: () => ({ top: 0 }),
        style: { setProperty() {} }, addEventListener() {}, removeEventListener() {},
        scrollTo: (to) => { scrolled.push([to.top, to.behavior]); if (to.behavior !== "smooth") scroller.scrollTop = to.top; } };
    const view = { getComputedStyle: (node) => ({ overflowY: node === scroller ? "auto" : "visible" }) };
    const top = { ownerDocument: { defaultView: view }, parentElement: scroller, querySelector: () => null };
    const row = { offsetHeight: 40, style: { setProperty() {} }, getBoundingClientRect: () => ({ top: 104 }) };
    const room = { getBoundingClientRect: () => ({ bottom: 224 - scroller.scrollTop }) };
    cells = []; at = 0;
    rememberState(state());
    App();
    cells[cells.findIndex((value) => value === null)] = 50;
    const refs = cells.filter((value) => typeof value === "object" && value !== null && value.current === null);
    refs[0].current = top;
    refs[1].current = row;
    refs[2].current = room;
    at = 0; effects = [];
    App();
    effects.filter((run) => /scrolledTo\.current = scroller\.scrollTop/.test(run)).forEach((run) => run());
    const shown = cells.findIndex((value) => value === "display");
    cells[shown] = "audio";
    at = 0; layoutEffects = [];
    App();
    layoutEffects.filter((run) => /shownTab/.test(run)).forEach((run) => run());
    assert.deepEqual(scrolled, [[120, "instant"]]);
    assert.equal(scroller.scrollTop, 120);
});

test("leaving the panel gives the scroller back the scroll padding it had", () => {
    // Decky's plugin list and other plugins' pages scroll in the same box: what the
    // panel set there to keep rows clear of what it pins does not stay on after it.
    const scroller = { scrollTop: 0, scrollHeight: 2000, clientHeight: 500, getBoundingClientRect: () => ({ top: 0 }),
        style: { scrollPaddingTop: "8px", setProperty() {} }, addEventListener() {}, removeEventListener() {}, scrollTo() {} };
    const view = { getComputedStyle: (node) => ({ overflowY: node === scroller ? "auto" : "visible" }) };
    const top = { ownerDocument: { defaultView: view }, parentElement: scroller, querySelector: () => null };
    const row = { offsetHeight: 40, style: { setProperty() {} }, getBoundingClientRect: () => ({ top: 230 - scroller.scrollTop }) };
    const room = { getBoundingClientRect: () => ({ bottom: 218 - scroller.scrollTop }) };
    cells = []; at = 0;
    rememberState(state());
    App();
    cells[cells.findIndex((value) => value === null)] = 50;
    const refs = cells.filter((value) => typeof value === "object" && value !== null && value.current === null);
    refs[0].current = top;
    refs[1].current = row;
    refs[2].current = room;
    at = 0; effects = []; layoutEffects = [];
    App();
    // As React runs them: what draws first (the panel measured, and the padding set),
    // then the scrolling watched.
    layoutEffects.filter((run) => /check\.current\(\)/.test(run) && !/shownTab/.test(run)).forEach((run) => run());
    assert.notEqual(scroller.style.scrollPaddingTop, "8px");
    const leave = effects.filter((run) => /"scroll"/.test(run)).map((run) => run());
    assert.equal(leave.length, 1);
    scroller.scrollTop = 300;
    layoutEffects.filter((run) => /check\.current\(\)/.test(run) && !/shownTab/.test(run)).forEach((run) => run());
    leave[0]();
    assert.equal(scroller.style.scrollPaddingTop, "8px");
});

test("the audio tab's codec and bit rate are off only while recording", () => {
    const off = (given) => slots("audio", given).named.slice(1, 3).map((node) => !!node.children[0].props.disabled);
    assert.deepEqual(off(state()), [false, false]);
    assert.deepEqual(off(state({ status: "recording", capturing: true, size: [1, 1] })), [true, true]);
    const [codec, kbps] = slots("audio", state({}, { audio_codec: "opus" })).named.slice(1, 3).map((node) => node.children[0].props);
    assert.deepEqual(codec.rgOptions.map((option) => option.data), ["aac", "opus"]);
    assert.equal(codec.selectedOption, "opus");
    assert.deepEqual(kbps.rgOptions.map((option) => option.label), ["128 kbps", "160 kbps"]);
    assert.equal(kbps.selectedOption, 160);
});

test("no tab ends with a line under its last control", () => {
    const ends = (tab, given) => {
        const page = slots(tab, given).nodes.find((node) => node.type === TabPage);
        const rows = all(page).filter((node) => node.type === "PanelSectionRow");
        return all(rows.at(-1)).some((node) => node.props.divider === true || node.props.bottomSeparator === "standard");
    };
    for (const tab of TABS) assert.equal(ends(tab, state()), false, tab);
    // Without the HDR options the frame rate comes last.
    assert.equal(ends("display", state({ hdr_settings: false })), false);
    assert.equal(ends("display", state({}, { method: "pw" })), false);
    assert.equal(ends("audio", state({}, { mic: true, mic_mode: "separate" })), false);
});

test("the codec's note is under the codec, and the error's buttons have no lines", () => {
    const { nodes } = slots("audio", state({ error: "drive_removed", output_removable: true }, { audio_codec: "opus" }));
    const rows = nodes.filter((node) => node.type === "PanelSectionRow");
    const at = rows.findIndex((row) => all(row).some((node) => node.props.id === "audioCodec"));
    const note = all(rows[at + 1]).find((node) => node.props.divider !== undefined);
    assert.equal(note?.children[0], "Sounds better at the same bitrate, but some video editors can't open it");
    assert.equal(note.props.divider, true);
    const buttons = nodes.filter((node) => node.type === "ButtonItem" && ["Mount Again", "Dismiss"].some((name) => node.children.includes(name)));
    assert.equal(buttons.length, 2);
    assert.deepEqual(buttons.map((node) => node.props.bottomSeparator), ["none", "none"]);
});

test("the tabs stay under the record card as the panel scrolls, covering the room above them once there", () => {
    const outer = (props) => TabRow({ tabs: TABS, tab: "display", onTab() {}, ...props });
    const covers = (node) => all(node).some((child) => child.props.className === "sr-tabs-cover");
    // Until the panel has measured where they stay, they rest.
    assert.equal(outer({}).props.style.position, undefined);
    const resting = outer({ stickAt: 104, cover: 12 });
    // As their names fold, they go up to the card, from 12 px under it to right under it.
    assert.deepEqual([resting.props.style.position, resting.props.style.top, resting.props.style.boxShadow], ["sticky", "calc(104px - 12px * var(--sr-fold, 0))", undefined]);
    assert.equal(TAB_GAP_FOLD_PX, 12);
    assert.equal(covers(resting), false);
    const stuck = outer({ stickAt: 104, stuck: true, cover: 12 });
    assert.ok(stuck.props.style.boxShadow);
    const cover = all(stuck).find((child) => child.props.className === "sr-tabs-cover");
    assert.equal(cover.props.style.height, "max(0px, calc(12px - 12px * var(--sr-fold, 0)))");
    // The panel pins them under the card folded, 12 px below it as they rest.
    cells = []; at = 0;
    rememberState(state());
    App();
    cells[cells.findIndex((value) => value === null)] = 50;
    at = 0;
    const row = all(App()).find((node) => node.type === TabRow).props;
    assert.deepEqual([row.stickAt, row.cover], [50 + 42 + 12, 12]);
});

test("folding the pinned tabs' names keeps the row's place, so nothing under it jumps", () => {
    const row = TabRow({ tabs: TABS, tab: "display", onTab() {}, stickAt: 50 });
    assert.equal(row.props.style.marginBottom, `calc(4px + ${TAB_FOLD_PX}px * var(--sr-fold, 0))`);
    // None of it is the tabs' own, which would collapse into the row's and not add up.
    assert.match(all(row).find((node) => node.type === "style").children[0], /\.sr-tabs \{[^}]*margin: -12px 16px 0;/);
    const css = all(row).find((node) => node.type === "style").children[0];
    // What the margin gives back is what folds: the names' 14 px and the 4 px above them.
    assert.match(css, /gap: calc\(4px \* \(1 - var\(--sr-fold, 0\)\)\)/);
    assert.match(css, /height: calc\(14px \* \(1 - var\(--sr-fold, 0\)\)\)/);
    assert.equal(TAB_FOLD_PX, 4 + 14);
    const set = {};
    foldTabs({ style: { setProperty: (name, value) => { set[name] = value; } } }, 0.5);
    assert.deepEqual(set, { "--sr-fold": "0.5" });
    foldTabs(null, 1);
});

test("focus on pinned tabs scrolls them up to where they stay, not to the panel's top", () => {
    const handler = (props) => all(TabRow({ tabs: TABS, tab: "display", onTab() {}, ...props }))
        .find((node) => node.props.fnScrollIntoViewHandler).props.fnScrollIntoViewHandler;
    let pinned = 0;
    assert.equal(handler({ stickAt: 50, pin: () => pinned++ })(), true);
    assert.equal(pinned, 1);
    // Before the panel has measured where they stay, they go with the record button, to the top.
    handler({ pin: () => pinned++ })();
    assert.equal(pinned, 1);
});

test("the dropdowns are lower than Steam's and marked like the lists of buttons", async () => {
    const { MENU_STYLE } = await import("../../src/panel.ts");
    const { Chevron } = await import("../../src/shared.ts");
    const menus = ["display", "audio"].flatMap((tab) => slots(tab, state()).named.filter((node) => node.props.menu));
    assert.deepEqual(menus.map((node) => node.props.id), ["method", "original", "quality", "maxHeight", "fps", "audioCodec", "audioKbps"]);
    for (const slot of menus) {
        // The slot is what the style finds the row and the button by.
        assert.equal(focus.Slot(slot.props).props.className, "sr-menu");
        const item = slot.children[0];
        const drawn = item.type(item.props);
        assert.equal(drawn.type, "DropdownItem");
        assert.equal(drawn.props.label, item.props.label);
        const value = drawn.props.renderButtonValue("KMS");
        assert.equal(value.children[0], "KMS");
        assert.equal(value.children[1].type, Chevron);
    }
    // A control that opens no list is left as Steam draws it.
    const mic = slots("audio", state()).named.find((node) => node.props.id === "mic");
    assert.equal(focus.Slot(mic.props).props.className, undefined);
    // A 32 px button (20 px of text) in a 48 px row, and Steam's triangle put away.
    assert.match(MENU_STYLE, /\.sr-menu > div \{ padding-top: 8px !important; padding-bottom: 8px !important; \}/);
    assert.match(MENU_STYLE, /\.sr-menu \[role="combobox"\] \{ padding: 6px 12px !important; \}/);
    assert.match(MENU_STYLE, /\.sr-menu \[role="combobox"\] > div > svg \{ display: none; \}/);
    const page = slots("display", state()).nodes.find((node) => node.type === TabPage);
    assert.equal(page.children[0].children[0], MENU_STYLE);
});
