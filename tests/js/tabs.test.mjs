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
const { TABS, TabPage, TabRow, shownTabs, useTab } = await import("../../src/tabs.ts");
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
    assert.deepEqual(slots("options", state()).ids, ["closeOnStart", "sounds", "shortcut", "shortcutButtons", "tools"]);
    const buttons = slots("tools", state()).nodes.filter((node) => node.type === "ButtonItem").slice(1);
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
    // Not where they cannot be read.
    assert.deepEqual(slots("options", state({ buttons: [] })).ids, ["closeOnStart", "sounds", "tools"]);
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
        assert.equal(nodes.slice(0, row).filter((node) => node.type === "ButtonItem").length, 3);
    }
});

test("the record button's icon is what a press does", () => {
    const icon = (changes) => {
        const button = slots("saved", state(changes)).nodes.find((node) => node.type === "ButtonItem");
        return [button.children[0].props.icon, !!button.props.disabled];
    };
    const size = [1, 1];
    assert.deepEqual(icon(), ["start", false]);
    assert.deepEqual(icon({ status: "starting" }), ["", true]);
    assert.deepEqual(icon({ status: "starting", capturing: true, size }), ["", true]);
    assert.deepEqual(icon({ status: "recording", capturing: true, size }), ["stop", false]);
    assert.deepEqual(icon({ status: "saving" }), ["", true]);
    assert.deepEqual(icon({ compare_step: "pw" }), ["", true]);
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
    assert.equal(note?.children[0], "Sounds better at the same bit rate, but some video editors can't open it");
    assert.equal(note.props.divider, true);
    const buttons = nodes.filter((node) => node.type === "ButtonItem" && ["Mount Again", "Dismiss"].some((name) => node.children.includes(name)));
    assert.equal(buttons.length, 2);
    assert.deepEqual(buttons.map((node) => node.props.bottomSeparator), ["none", "none"]);
});

test("the tabs stay under the title as the panel scrolls, covering it once there", () => {
    const outer = (props) => TabRow({ tabs: TABS, tab: "display", onTab() {}, ...props });
    const covers = (node) => all(node).some((child) => child.props.className === "sr-tabs-cover");
    // While recording the status card and the stop button stay there instead.
    assert.equal(outer({}).props.style, undefined);
    const resting = outer({ stickAt: 50 });
    assert.deepEqual([resting.props.style.position, resting.props.style.top, resting.props.style.boxShadow], ["sticky", "50px", undefined]);
    assert.equal(covers(resting), false);
    const stuck = outer({ stickAt: 50, stuck: true });
    assert.ok(stuck.props.style.boxShadow);
    const cover = all(stuck).find((child) => child.props.className === "sr-tabs-cover");
    assert.equal(cover.props.style.height, "50px");
});

test("focus on pinned tabs scrolls them up to where they stay, not to the panel's top", () => {
    const handler = (props) => all(TabRow({ tabs: TABS, tab: "display", onTab() {}, ...props }))
        .find((node) => node.props.fnScrollIntoViewHandler).props.fnScrollIntoViewHandler;
    let pinned = 0;
    assert.equal(handler({ stickAt: 50, pin: () => pinned++ })(), true);
    assert.equal(pinned, 1);
    // While recording they go with the record button, to the top.
    handler({ pin: () => pinned++ })();
    assert.equal(pinned, 1);
});
