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

const { ButtonGlyph, DottedIcon, LineIcon } = await import("../../src/shared.ts");
const focus = await import("../../src/focus.ts");
const { App } = await import("../../src/panel.ts");
const { LengthMarks, ReplaySaveButton, StoreNote, StoreSlider, storeAdvice } = await import("../../src/replay.ts");
const { openRemoveDrive } = await import("../../src/player.ts");
const { TAB_FOLD_PX, TAB_GAP_FOLD_PX, TABS, TabPage, TabRow, foldTabs, useTab } = await import("../../src/tabs.ts");
const { UpdateCard } = await import("../../src/update.ts");
const { rememberState } = await import("../../src/watch.ts");

const all = (node) => (Array.isArray(node) ? node.flatMap(all)
    : node && typeof node === "object" ? [node, ...all(node.children ?? []), ...all(node.props.children ?? [])] : []);
const state = (changes = {}, prefs = {}) => ({
    status: "idle", capturing: false, elapsed: 0, error: "", original_color: "pale", planes_usable: true,
    hdr_settings: true, buttons: ["steam", "menu"], preview_kbps: { 800: 1, 1080: 1 }, max_heights: [0, 720], video_codecs: ["h264", "hevc"], hdr_games_choices: ["sdr", "hdr"], audio_codecs: ["aac", "opus"], audio_kbps_choices: [160, 128], output_dir: "/v",
    output_dir_custom: true, free_gb: 1, latest_file: "/v/a.mp4", recordings: 512, recordings_bytes: 10.9 * 1024 ** 3, transfer: null,
    replay: { state: "off", saving: false, seconds: [30, 60, 90, 120, 150, 180, 210, 240, 270, 300], size: [1280, 800], bytes: 46 * 1024 ** 2,
        suits: { memory: "good", ssd: "possible", auto: "good" }, auto_place: "memory", memory_seconds: 30, ssd_room: 2.9 * 1024 ** 3, clip_room: 0, ssd_hour: 5.5 * 1024 ** 3 },
    update: { installed: "1.2.0", version: "", checked: 1, step: "", check_error: "", error: "", busy: false },
    defaults: { method: "kms", original_colors: "auto", quality: "preset_default", max_height: 0, fps: 60, video_codec: "h264", hdr_games: "sdr", audio_codec: "aac", audio_kbps: 160 },
    prefs: { method: "kms", original_colors: "auto", quality: "custom", custom_mbps: 10, max_height: 0, fps: 60, hdr_paper_white: 203,
        video_codec: "h264", hdr_games: "sdr", audio_codec: "aac", audio_kbps: 160, mic: false, mic_mode: "mix", shortcut: true, shortcut_buttons: ["steam", "menu"], tools: true, sounds: { start: true, stop: true, replay: true },
        replay: false, replay_seconds: 30, replay_store: "auto", replay_shortcut: false, replay_shortcut_buttons: ["steam", "r5"], update_check: true, ...prefs },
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
    assert.deepEqual(slots("display", state()).ids, ["method", "original", "videoCodec", "quality", "customMbps", "maxHeight", "fps", "hdrGames", "hdrPeak", "hdrPaperWhite"]);
    assert.deepEqual(slots("audio", state()).ids, ["audioCodec", "audioKbps", "mic", "micMono", "micMode"]);
    assert.deepEqual(slots("options", state()).ids, ["closeOnStart", "sounds", "savedToast", "shortcut", "shortcutButtons", "tools", "log", "updateCheck", "updateAuto", "updatePre"]);
    assert.deepEqual(slots("replay", state()).ids, ["replay", "replaySeconds", "replayGameOnly", "replayShortcut", "replayButtons", "replayStore"]);
    const buttons = slots("options", state()).nodes.filter((node) => node.type === "ButtonItem");
    assert.deepEqual(buttons.slice(2, -1).map((node) => node.children[0].children?.[0] ?? node.children[0]), ["View Log", "Show Color Test Pattern"]);
    assert.deepEqual(slots("saved", state()).ids, ["last", "recordings", "change"]);
    // The first where none, or one no longer there, is kept.
    assert.equal(slots("gone", state()).ids[0], "method");
});

test("each recording sound is turned on and off by itself", () => {
    const told = [];
    answers.set_sound = (...given) => { told.push(given); return new Promise(() => {}); };
    const row = slots("options", state({}, { sounds: { start: false, stop: true, replay: true } })).named.find((node) => node.props.id === "sounds").children[0];
    const shown = all(row.type(row.props)).filter((node) => node.props.role === "switch");
    assert.deepEqual(shown.map((node) => [node.children.at(-1), node.props["aria-checked"]]), [["Start", false], ["Stop", true], ["Replay", true]]);
    for (const { props } of shown) props.onActivate();
    assert.deepEqual(told, [["start", true], ["stop", false], ["replay", false]]);
    // The Field around them would keep a touched one's focus on the last that had it.
    for (const { props } of shown) {
        let stopped = 0;
        props.onMouseDown?.({ stopPropagation: () => stopped++ });
        assert.equal(stopped, 1);
    }
    delete answers.set_sound;
});

test("while recording only what it is made with cannot be changed", () => {
    for (const status of ["starting", "recording", "saving"]) {
        const off = (tab) => slots(tab, state({ status, capturing: status === "recording", size: [1, 1] })).named.slice(1)
            .filter((node) => node.children[0].props.disabled).map((node) => node.props.id);
        assert.deepEqual(off("display"), slots("display", state()).ids);
        assert.deepEqual(off("audio"), slots("audio", state()).ids);
        assert.deepEqual(off("options"), []);
        assert.deepEqual(off("replay"), []);
    }
    // The microphone goes on and off where the backend says it can; how it is saved stays.
    const audio = slots("audio", state({ status: "recording", capturing: true, size: [1, 1], mic_switchable: true }, { mic: true })).named.slice(1);
    assert.deepEqual(audio.filter((node) => !node.children[0].props.disabled).map((node) => node.props.id), ["mic"]);
});

test("while the replay holds a game's last moments, only the microphone can be changed, and the tabs say why", () => {
    const look = (tab, replay, changes = {}) => {
        const { nodes, named } = slots(tab, state({ replay: { ...state().replay, state: replay }, ...changes }, { mic: true }));
        return {
            free: named.slice(1).filter((node) => !node.children[0].props.disabled).map((node) => node.props.id),
            told: nodes.flatMap((node) => node.children ?? []).filter((child) => / (while recording|during a replay)$/.test(child)),
        };
    };
    for (const replay of ["on", "starting"]) {
        assert.deepEqual(look("display", replay), { free: [], told: ["Cannot be changed during a replay"] });
        assert.deepEqual(look("audio", replay, { mic_switchable: replay === "on" }),
            { free: replay === "on" ? ["mic"] : [], told: ["Only the mic can change during a replay"] });
        assert.deepEqual(look("replay", replay).free, slots("replay", state()).ids);
    }
    // As much room over it, with the 4 px under the tabs, as under it.
    const note = slots("audio", state({ status: "recording", capturing: true, size: [1, 1] })).nodes.find((node) => node.props?.first);
    const { paddingTop, paddingBottom } = note.type({ ...note.props, children: note.children }).props.style;
    assert.equal(parseInt(paddingTop) + 4, parseInt(paddingBottom));
    // A lock before it, so that it is not taken for an option's own note.
    const [lock, words] = note.children[0].children;
    assert.deepEqual([lock.props.size, lock.props.shapes.map(([shape]) => shape), words], [13, ["rect", "path"], "Cannot be changed while recording"]);
    // Nothing is lost by a change: no game runs, or it is off.
    for (const replay of ["off", "waiting"]) {
        for (const tab of ["display", "audio"]) assert.deepEqual(look(tab, replay), { free: slots(tab, state()).ids, told: [] });
    }
    // A recording says so too: the microphone only where it can be.
    const every = "Cannot be changed while recording", mic = "Only the mic can change while recording";
    for (const [changes, told] of [[{ status: "starting" }, mic], [{ status: "recording", mic_switchable: true }, mic],
        [{ status: "recording" }, every], [{ status: "saving" }, every]]) {
        const recording = { capturing: changes.status === "recording", size: [1, 1], ...changes };
        assert.deepEqual(look("display", "paused", recording).told, [every]);
        assert.deepEqual(look("audio", "off", recording).told, [told]);
        assert.deepEqual(look("options", "off", recording).told, []);
    }
});

test("the record card shows the microphone at the end of what is recorded", () => {
    // The lines, the one with the microphone's sign marked.
    const lines = (changes, prefs) => all(recordCard(slots("saved", state(changes, prefs)).nodes)).find((node) => node.props?.className === "sr-record-notes")
        .children[0].children.filter(Boolean).map((note) => {
            const [line] = note.children;
            if (typeof line === "string") return line;
            assert.equal(line.children[1].props["aria-label"], "Record Microphone");
            return `${line.children[0]} (mic)`;
        });
    assert.deepEqual(lines({}, { mic: true }), ["Ready · KMS · 60 FPS (mic)"]);
    assert.deepEqual(lines({}, { mic: false }), ["Ready · KMS · 60 FPS"]);
    const recording = { status: "recording", capturing: true, size: [1280, 800], kbps: 12000, fps: 60, hdr: "" };
    assert.deepEqual(lines({ ...recording, mic_recorded: true }, { mic: true }), ["1280x800 · 12 Mbps", "60 FPS SDR (mic)"]);
    assert.deepEqual(lines({ ...recording, hdr: "external", mic_recorded: true }, { mic: true }), ["1280x800 · 12 Mbps", "60 FPS HDR → SDR", "HDR10 display (mic)"]);
    assert.deepEqual(lines({ ...recording, hdr: "external", hdr10: true, mic_recorded: true }, { mic: true }), ["1280x800 · 12 Mbps", "60 FPS HDR (mic)"]);
    // Folded, the lines gone, beside the title or the timer, as far as it is folded.
    const folded = (changes, prefs) => {
        const nodes = all(recordCard(slots("saved", state(changes, prefs)).nodes));
        const title = nodes.find((node) => node.props?.className === "sr-record-title");
        assert.equal(title.props.style.whiteSpace, "nowrap");
        assert.match(nodes.find((node) => node.type === "style").children[0], /\.sr-record-mic \{ [^}]*opacity: var\(--sr-card-fold, 0\); \}/);
        return title.children.map((child) => child?.props?.className ?? child).filter(Boolean);
    };
    assert.deepEqual(folded({}, { mic: true }), ["Start Recording", "sr-record-mic"]);
    assert.deepEqual(folded({}, { mic: false }), ["Start Recording"]);
    assert.equal(folded({ ...recording, mic_recorded: true }, { mic: true })[1], "sr-record-mic");
    for (const changes of [{ ...recording, mic_recorded: false }, { status: "saving" }]) {
        assert.equal(folded(changes, { mic: true }).length, 1);
    }
    // On, but it has no device or failed.
    assert.deepEqual(lines({ ...recording, mic_recorded: false }, { mic: true }), ["1280x800 · 12 Mbps", "60 FPS SDR"]);
});

test("original colors always tells how the replay has them, while it is on", () => {
    const told = (prefs) => slots("display", state({}, prefs)).nodes.flatMap((node) => node.children)
        .find((child) => typeof child === "string" && /original colors/.test(child));
    const always = "Always records games in their original colors. Your screen may look paler while recording";
    assert.equal(told({ original_colors: "always" }), always);
    assert.equal(told({ original_colors: "always", replay: true }), `${always}. While only a replay is recorded, it works like Auto`);
    for (const original_colors of ["auto", "off"]) assert.doesNotMatch(told({ original_colors, replay: true }), /replay/);
});

test("the tools unfold under a button after the settings", async () => {
    const shown = (tools, changes) => {
        const { ids, nodes, named } = slots("options", state(changes, { tools }));
        const button = named.find((node) => node.props.id === "tools").children[0];
        return { ids, open: button.children[0].props.open, button, patterns: nodes.filter((node) => node.children?.[0] === "Show Color Test Pattern").length };
    };
    const folded = shown(false);
    assert.deepEqual([folded.ids.slice(-4), folded.open, folded.patterns], [["tools", "updateCheck", "updateAuto", "updatePre"], false, 0]);
    const open = shown(true);
    assert.deepEqual([open.ids.slice(-5), open.open, open.patterns], [["tools", "log", "updateCheck", "updateAuto", "updatePre"], true, 1]);
    // Also while recording.
    const told = [];
    answers.set_tools = (value) => { told.push(value); return new Promise(() => {}); };
    const recording = { status: "recording", capturing: true, size: [1, 1] };
    for (const { button } of [folded, open, shown(false, recording)]) {
        assert.equal(!!button.props.disabled, false);
        button.props.onClick();
    }
    assert.deepEqual(told, [true, false, true]);
    delete answers.set_tools;
    // The mark turns over as they unfold.
    const mark = (props) => all(props.type(({ ...props.props, children: props.children }))).find((node) => node.props.style?.transform)?.props.style.transform;
    assert.deepEqual([mark(folded.button.children[0]), mark(open.button.children[0])], ["none", "rotate(180deg)"]);
    // The tab they had is the settings' now.
    assert.equal(slots("tools", state()).ids[0], "closeOnStart");
});

test("the tabs are as wide as each other, with nothing beside them", () => {
    cells = []; at = 0;
    const row = all(TabRow({ tab: "display", onTab() {} })).find((node) => node.props.className === "sr-tabs");
    assert.deepEqual(row.children.flat().map((node) => node.props.key), TABS);
    assert.deepEqual(TABS, ["display", "audio", "replay", "options", "saved"]);
});

test("a recording made by a fallback has a dot on the way to the log view", () => {
    // On the settings' tab, on the tools' button while they are folded, then on the log's.
    const dots = (changes, tools) => {
        const { nodes } = slots("options", state(changes, { tools }));
        const row = nodes.find((node) => node.type === TabRow);
        const found = { tab: all(row.type(row.props)).filter((node) => node.props.role === "tab" && all(node).some((child) => child.type === DottedIcon)).map((node) => node.props.key) };
        for (const icon of ["tools", "log"]) {
            const label = nodes.find((node) => node.props.icon === icon);
            const drawn = label ? all(label.type({ ...label.props, children: label.children })) : [];
            found[icon] = drawn.filter((node) => node.type === DottedIcon).length;
            // The plain icon is there where the dotted one is not.
            assert.equal(drawn.filter((node) => [LineIcon, DottedIcon].includes(node.type)).length, label ? 1 : 0);
        }
        return found;
    };
    assert.deepEqual(dots({}, true), { tab: [], tools: 0, log: 0 });
    assert.deepEqual(dots({ fallback_unseen: true }, false), { tab: ["options"], tools: 1, log: 0 });
    assert.deepEqual(dots({ fallback_unseen: true }, true), { tab: ["options"], tools: 0, log: 1 });
    // Told in words too.
    const row = slots("display", state({ fallback_unseen: true })).nodes.find((node) => node.type === TabRow);
    const dotted = all(row.type(row.props)).find((node) => node.type === DottedIcon);
    const icon = all(DottedIcon(dotted.props));
    assert.equal(icon.find((node) => node.props.role === "img").props["aria-label"], "Fallback method");
    assert.deepEqual(icon.find((node) => node.type === LineIcon).props.shapes, dotted.props.shapes);
});

test("a new version of the plugin has a card, and a dot on the way to it", () => {
    const found = { installed: "1.2.0", version: "1.2.1", checked: 1, step: "", check_error: "", error: "", busy: false };
    const shown = (changes) => {
        const { nodes } = slots("options", state(changes));
        const row = nodes.find((node) => node.type === TabRow);
        const dots = all(row.type(row.props)).filter((node) => node.props.role === "tab").flatMap((tab) =>
            all(tab).filter((node) => node.type === DottedIcon).map((node) => [tab.props.key, node.props.label, all(DottedIcon(node.props)).find((dot) => dot.props.role === "img").props.style.background]));
        const page = all(nodes.find((node) => node.type === TabPage)).filter((node) => node.type === "PanelSectionRow");
        return { dots, first: page[0].children[0].type === UpdateCard, cards: nodes.filter((node) => node.type === UpdateCard).length };
    };
    assert.deepEqual(shown({}), { dots: [], first: false, cards: 0 });
    assert.deepEqual(shown({ update: found }), { dots: [["options", "New Version 1.2.1", "#1a9fff"]], first: true, cards: 1 });
    // What went wrong comes first.
    assert.deepEqual(shown({ update: found, fallback_unseen: true }).dots, [["options", "Fallback method", "#ffc107"]]);
});

test("a new version is looked for as the panel comes up, and when asked", () => {
    const told = [];
    answers.check_update = (...given) => { told.push(["check", ...given]); return new Promise(() => {}); };
    answers.set_update_check = (...given) => { told.push(["auto", ...given]); return new Promise(() => {}); };
    answers.set_update_prereleases = (...given) => { told.push(["pre", ...given]); return new Promise(() => {}); };
    const { named } = slots("options", state({ status: "recording", capturing: true, size: [1, 1] }));
    // Without the panel's timers, which would go on after the test.
    const { setInterval } = globalThis;
    globalThis.setInterval = () => 0;
    try { for (const run of effects) try { run(); } catch { /* those of what is not drawn here */ } }
    finally { globalThis.setInterval = setInterval; }
    assert.deepEqual(told, [["check", false]]);
    named.at(-3).children[0].props.onClick();
    const auto = named.at(-2).children[0].props;
    assert.equal(auto.checked, true);
    auto.onChange(false);
    const pre = named.at(-1).children[0].props;
    assert.deepEqual([pre.label, pre.checked, pre.disabled], ["Include Pre-releases", false, undefined]);
    pre.onChange(true);
    assert.equal(slots("options", state({}, { update_prereleases: true })).named.at(-1).children[0].props.checked, true);
    assert.deepEqual(told.slice(1), [["check", true], ["auto", false], ["pre", true]]);
    delete answers.set_update_prereleases;
    delete answers.check_update;
    delete answers.set_update_check;
});

test("while a new version is looked for, another press asks for nothing", async () => {
    const answer = [];
    answers.check_update = () => new Promise((done, fail) => answer.push([done, fail]));
    const { named } = slots("options", state());
    const press = named.at(-3).children[0].props.onClick;
    press();
    press();
    assert.equal(answer.length, 1);
    for (const at of [0, 1]) {
        answer.at(-1)[at](state());  // told, then not
        await new Promise(setImmediate);
        press();
        press();
        assert.equal(answer.length, at + 2);
    }
    delete answers.check_update;
});

test("a new version that was asked for has the focus on its card", async () => {
    const found = { installed: "1.2.0", version: "1.2.1", checked: 1, step: "", check_error: "", error: "", busy: false };
    const focused = [];
    const pressed = async (update, onButton = true) => {
        answers.check_update = async () => state({ update });
        effects = [];
        const { nodes, named } = slots("options", state());
        focus.slotElements.updateCheck = { querySelector: (what) => (what === ".gpfocus" && onButton ? {} : null) };
        focus.slotElements.update = { querySelector: () => null, focus: () => focused.push("update") };
        const step = () => effects.filter((run) => String(run).includes("slotElements.update)")).forEach((run) => run());
        step();  // as the panel comes up
        named.at(-3).children[0].props.onClick();
        await new Promise(setImmediate);
        effects = []; at = 0;
        const cards = all(App()).filter((node) => node.type === UpdateCard).length;
        step();
        return [cards, focused.splice(0).length];
    };
    assert.deepEqual(await pressed(found), [1, 1]);
    assert.deepEqual(await pressed({ ...found, version: "" }), [0, 0]);
    assert.deepEqual(await pressed({ ...found, check_error: "unreachable" }), [1, 0]);  // from before
    assert.deepEqual(await pressed(found, false), [1, 0]);  // gone on meanwhile
    delete answers.check_update;
    delete focus.slotElements.updateCheck;
    delete focus.slotElements.update;
});

test("the last recording, the list and the save folder are buttons that tell what they are", () => {
    const saved = (changes) => {
        const { ids, nodes, named } = slots("saved", state(changes));
        const told = nodes.filter((node) => node.props.name && "side" in node.props || ["last", "recordings"].includes(node.props.icon));
        return { ids, named, told: told.map((node) => [node.props.name, node.props.side, node.children[0], node.props.icon]) };
    };
    const last = ["Last Recording", undefined, "2026-12-15 01:42 · KMS", "last"];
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
    for (const busy of [{ status: "recording", capturing: true, size: [1, 1] }, { status: "saving" }]) {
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
    const { ids, named } = slots("options", state({}, { shortcut: false, tools: false }));
    assert.equal(ids.at(-5), "shortcutButtons");
    assert.equal(!!named.at(-5).children[0].props.disabled, false);
    // Its note shows STEAM and ⋯ as their pictures.
    const note = all(named.at(-6).children[0].props.description).filter((node) => node.type === ButtonGlyph);
    assert.deepEqual(note.map((node) => [node.props.name, node.props.inline]), [["steam", true], ["qam", true]]);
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

test("a page shorter than the panel gets all of its room at once", async () => {
    const { givePageRoom } = await import("../../src/panel.ts");
    // As a browser tells it: scrollHeight is never less than clientHeight.
    const scroller = (content) => {
        const set = [];
        return {
            clientHeight: 752, set, room: 0,
            get scrollHeight() { return Math.max(content + this.room, this.clientHeight); },
            style: { setProperty(name, value) { assert.equal(name, "--sr-page-room"); set.push(value); page.room = parseFloat(value); } },
        };
    };
    let page = scroller(446);
    // The Saved tab with the interface at 1.28: 52 to scroll, and 306 short of the panel.
    let room = givePageRoom(page, page, 52, 0);
    assert.deepEqual([room, page.room, page.scrollHeight - page.clientHeight], [358, 358, 52]);
    // It stays so, with nothing set anew.
    page.set.length = 0;
    assert.equal(givePageRoom(page, page, 52, room), 358);
    assert.deepEqual(page.set, []);
    // Put in after a longer page's lesser room; and a long one gives it back.
    page = scroller(446);
    page.room = 143;
    room = givePageRoom(page, page, 52, 143);
    assert.deepEqual([room, page.room], [358, 358]);
    page = scroller(1400);
    page.room = 358;
    room = givePageRoom(page, page, 52, 358);
    assert.deepEqual([room, page.set], [0, ["0px"]]);
});

test("focus on a tab shows it, though not as the panel comes up", (context) => {
    context.mock.timers.enable({ apis: ["Date"], now: 1000000 });
    const chosen = [];
    const draw = () => {
        at = 0;
        return all(TabRow({ tab: "display", onTab: (id) => chosen.push(id) })).filter((node) => node.props.role === "tab");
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
    assert.deepEqual(chosen, ["audio", "replay"]);
});

test("a drive is removed from the Saved tab, while nothing uses it", () => {
    const eject = (changes) => slots("saved", state(changes)).named.find((node) => node.props.id === "eject");
    assert.equal(eject({}), undefined);
    const button = (changes) => eject({ drives_mounted: true, ...changes }).children[0];
    assert.equal(button({}).props.disabled, false);
    asked.length = 0;
    button({}).props.onClick();
    assert.deepEqual(asked, ["removable_drives"]);
    for (const busy of [{ status: "saving" },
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

test("the list comes back on the recording shown last in HDR, with the player where that did not work", async () => {
    const { openLastRecording } = await import("../../src/recordings.ts");
    const opened = [];
    globalThis.DFL.showModal = (node) => opened.push(node);
    const items = Array.from({ length: 250 }, (_, i) => ({ name: `r${i}.mp4`, size: 1, mtime: i }));
    answers.list_recordings = () => Promise.resolve({ items, recovering: [], base_url: "" });
    answers.start_viewer = async () => ({ exe: "x", options: "y" });
    // Steam, as viewer.test.mjs has it: here only what is needed to run and end at once.
    let tell;
    globalThis.appStore = { GetAppOverviewByAppID: () => ({ display_name: "Screen Recorder" }) };
    // Hidden, it stays: one that is not is tried to be removed for 12 s, and the tests end only then.
    globalThis.collectionStore = { SetAppsAsHidden() {}, BIsHidden: () => true };
    globalThis.SteamClient = {
        Apps: { AddShortcut: async () => 7, SetShortcutName() {}, SetShortcutExe() {}, SetShortcutLaunchOptions() {},
            RegisterForAppDetails: (app, told) => { setTimeout(() => told({ strDisplayName: "Screen Recorder", strShortcutLaunchOptions: "y" })); return { unregister() {} }; },
            RunGame: () => tell({ unAppID: 7, bRunning: false }) },
        GameSessions: { RegisterForAppLifetimeNotifications: (told) => { tell = told; return { unregister() {} }; } },
    };
    openLastRecording("/v/r0.mp4");
    await new Promise(setImmediate);
    const { onWatch } = opened.pop().props;
    for (const [error, playing] of [["", false], ["broken", true]]) {
        answers.viewer_ended = async () => ({ name: "r205.mp4", error });
        let closed = 0;
        onWatch(items[0], 0, () => closed++);
        await new Promise((done) => setTimeout(done, 30));
        assert.deepEqual([closed, opened.length], [1, 1]);
        const { type: List, props } = opened.pop();
        cells = []; at = 0; effects = []; layoutEffects = [];
        const draw = () => { at = 0; return all(List({ ...props, closeModal() {} })); };
        const title = draw().find((node) => node.props.className === "sr-head").props.ref;
        const focused = [];
        title.current = { offsetWidth: 573, ownerDocument: { defaultView: { getComputedStyle: () => ({ overflowY: "" }) } },
            parentNode: { querySelector: (what) => ({ querySelector: () => null, focus: () => focused.push(what) }) } };
        layoutEffects.forEach((run) => run());
        effects.filter((run) => String(run).includes("takeSteamFocus")).forEach((run) => run());
        // The third page of 99, whose cards are named for it to be found by.
        const cards = draw().filter((node) => node.type?.name === "AlbumCard");
        assert.deepEqual([cards.length, cards[7].props.item.name], [52, "r205.mp4"]);
        assert.equal(cards[7].type(cards[7].props).props["data-name"], "r205.mp4");
        await new Promise((done) => setTimeout(done, 80));
        assert.deepEqual(focused, ['[data-name="r205.mp4"]']);
        assert.deepEqual(opened.splice(0).map((node) => [node.type.name, node.props.index]), playing ? [["PlayerModal", 205]] : []);
    }
    for (const name of ["list_recordings", "start_viewer", "viewer_ended"]) delete answers[name];
    delete globalThis.collectionStore;
    toasts.length = 0;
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
    const refs = () => all(TabRow({ tab: "audio", onTab() {} })).filter((node) => node.props.role === "tab");
    refs().forEach((node) => node.props.ref({ focus: () => focused.push(node.props.key) }));
    cells = [];
    let remove = () => {};
    const draw = () => { remove(); at = 0; effects = []; const [tab] = useTab(); remove = effects[0](); return tab; };
    const press = (button) => {
        const event = new CustomEvent("vgp_onbuttondown", { detail: { button }, cancelable: true });
        panel.dispatchEvent(event);
        return [draw(), event.defaultPrevented];
    };
    assert.equal(draw(), "audio");
    assert.deepEqual(press(5), ["display", true]);
    assert.deepEqual(press(5), ["display", true]);
    assert.deepEqual(press(1), ["display", false]);
    for (const tab of ["audio", "replay", "options", "saved", "saved"]) assert.deepEqual(press(6), [tab, true]);
    assert.deepEqual(focused, ["display", "audio", "replay", "options", "saved"]);
    assert.equal(stored["screen-recorder.tab"], "saved");
    assert.deepEqual(sounds, [20, 25, 20, 20, 20, 20, 25]);
    delete globalThis.SteamUIStore;
    assert.deepEqual(press(5), ["options", true]);
    remove();
    assert.deepEqual(press(5)[0], "options");
    focus.ScrollPanel().props.ref(null);
});

test("the focus goes to the record card as the replay's button goes", () => {
    const kept = (replay) => state({ replay: { ...state().replay, state: replay } });
    for (const [focused, moved] of [[null, ["toggle"]], [{}, []]]) {
        const taken = [];
        cells = [];
        focus.ScrollPanel().props.ref(Object.assign(new EventTarget(), { ownerDocument: { querySelector: () => focused } }));
        const draw = (given) => {
            at = 0; effects = [];
            rememberState(given);
            if (cells.length) cells[0] = given;
            all(App()).filter((node) => node.type === focus.Slot).forEach((node) =>
                focus.Slot(node.props).props.ref({ focus: () => taken.push(node.props.id) }));
            return effects.find((run) => /couldSave/.test(run));
        };
        // Steam has yet to place it as the panel comes up.
        draw(kept("waiting"))();
        draw(kept("on"))();
        draw(kept("starting"))();
        assert.deepEqual(taken, []);
        draw(kept("waiting"))();
        assert.deepEqual(taken, moved);
    }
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

test("opened again further down, the panel scrolls focus on the tabs to where their names show", () => {
    // Steam keeps the menu's scroller where it was while the panel is built anew: the tabs
    // are stuck from the start (at 50 + 42 + 12), 12 px over where the room under the card
    // ends, as they rest. They pin at 22 px.
    const scrolled = [];
    const scroller = { scrollTop: 300, scrollHeight: 2000, clientHeight: 500, getBoundingClientRect: () => ({ top: 0 }),
        style: { setProperty() {} }, addEventListener() {}, removeEventListener() {}, scrollTo: (to) => scrolled.push(to.top) };
    const view = { getComputedStyle: (node) => ({ overflowY: node === scroller ? "auto" : "visible" }) };
    const top = { offsetHeight: 114, ownerDocument: { defaultView: view }, parentElement: scroller, querySelector: () => null };
    const folds = [];
    const row = { offsetHeight: 40, style: { position: "sticky", setProperty: (name, value) => folds.push(value) },
        getBoundingClientRect: () => ({ top: row.style.position === "static" ? 126 - scroller.scrollTop : Math.max(126 - scroller.scrollTop, 104) }) };
    const room = { getBoundingClientRect: () => ({ bottom: 138 - scroller.scrollTop }) };
    cells = []; at = 0;
    rememberState(state());
    App();
    cells[cells.findIndex((value) => value === null)] = 50;
    const refs = cells.filter((value) => typeof value === "object" && value !== null && value.current === null);
    refs[0].current = top;
    refs[1].current = row;
    refs[2].current = room;
    at = 0; layoutEffects = [];
    const pin = all(App()).find((node) => node.type === TabRow).props.pin;
    const check = () => layoutEffects.filter((run) => /check\.current\(\)/.test(run) && !/shownTab/.test(run)).forEach((run) => run());
    // Not shown yet: where things are says nothing.
    const shown = [row.getBoundingClientRect, room.getBoundingClientRect];
    top.offsetHeight = row.offsetHeight = 0;
    row.getBoundingClientRect = room.getBoundingClientRect = () => ({ top: 0, bottom: 0 });
    check();
    [top.offsetHeight, row.offsetHeight] = [114, 40];
    [row.getBoundingClientRect, room.getBoundingClientRect] = shown;
    check();
    assert.equal(row.style.position, "sticky");
    // Back to the top (resetPanelScroll), and Steam puts focus on the tabs before the
    // scrolling is told.
    scroller.scrollTop = 0;
    pin();
    assert.deepEqual(scrolled, [22]);
    // There their names show whole.
    scroller.scrollTop = 22;
    check();
    assert.equal(folds.at(-1), "0");
});

// The panel over a scroller that Steam keeps, with a card 64 px tall, or 82 while recording:
// the tabs rest 12 px over where the room under it ends, and pin at 22 px, or 40.
const keptScroller = () => {
    const scrolled = [];
    const scroller = { scrollTop: 0, scrollHeight: 2000, clientHeight: 500, getBoundingClientRect: () => ({ top: 0 }),
        style: { setProperty() {} }, addEventListener() {}, removeEventListener() {}, querySelector: () => null,
        scrollTo: (to) => { scrolled.push([to.top, to.behavior]); scroller.scrollTop = to.top; } };
    const view = { getComputedStyle: (node) => ({ overflowY: node === scroller ? "auto" : "visible" }) };
    const it = { scroller, scrolled, card: 64, leave: null };
    const build = () => {
        const top = { offsetHeight: 114, ownerDocument: { defaultView: view }, parentElement: scroller, querySelector: () => null };
        const rests = () => 62 + it.card - scroller.scrollTop;
        const row = { offsetHeight: 40, style: { position: "sticky", setProperty: (name, value) => { it.names = value; } },
            getBoundingClientRect: () => ({ top: row.style.position === "static" ? rests() : Math.max(rests(), 104) }) };
        const room = { getBoundingClientRect: () => ({ bottom: rests() + 12 }) };
        cells = []; at = 0;
        rememberState(state());
        App();
        cells[cells.findIndex((value) => value === null)] = 50;
        const refs = cells.filter((value) => typeof value === "object" && value !== null && value.current === null);
        [refs[0].current, refs[1].current, refs[2].current] = [top, row, room];
        at = 0; layoutEffects = []; effects = [];
        it.panel = App();
        const drawn = layoutEffects.filter((run) => /check\.current\(\)/.test(run) && !/shownTab/.test(run));
        const watching = effects.filter((run) => /"scroll"/.test(run));
        let told;
        scroller.addEventListener = (name, listener) => { told = listener; };
        it.draw = () => drawn.forEach((run) => run());
        it.scroll = (to) => { scroller.scrollTop = to; told(); };
        it.draw();
        it.leave = watching[0]();
    };
    build();
    return it;
};

test("the tabs stay pinned as a recording begins and ends", () => {
    const it = keptScroller();
    const change = (card) => { it.card = card; it.draw(); };
    it.scroll(22);
    change(82);
    assert.deepEqual([it.scroller.scrollTop, it.names], [40, "0"]);
    change(64);
    assert.deepEqual([it.scroller.scrollTop, it.names], [22, "0"]);
    assert.deepEqual(it.scrolled, [[40, "instant"], [22, "instant"]]);
    // Further down as far as before.
    it.scroll(200);
    change(82);
    assert.equal(it.scroller.scrollTop, 218);
    // At the top, or on the way to where they pin, nothing moves.
    for (const top of [0, 10]) {
        change(64);
        it.scroll(top);
        change(82);
        assert.equal(it.scroller.scrollTop, top);
    }
    it.leave();
});

test("a recording told of as the menu opens takes the scroll to the tabs along", (context) => {
    // Steam begins at the top and puts focus on the tab, which scrolls to where they pin
    // with the card as it was.
    context.mock.timers.enable({ apis: ["Date"], now: 50000 });
    const it = keptScroller();
    const row = all(it.panel).find((node) => node.type === TabRow);
    it.scroller.scrollTo = (to) => { it.scrolled.push([to.top, to.behavior]); };
    row.props.pin();
    context.mock.timers.tick(50);
    it.scroll(4);
    assert.equal(it.scroller.style.overflowAnchor, "none");
    it.card = 82;
    it.draw();
    assert.deepEqual(it.scrolled, [[22, "smooth"], [40, "smooth"]]);
    // From further down as well, not on from there.
    it.scroll(100);
    it.card = 64;
    it.draw();
    assert.deepEqual(it.scrolled.at(-1), [22, "smooth"]);
    it.scroll(4);
    // Not where it was over by then.
    context.mock.timers.tick(600);
    it.card = 82;
    it.draw();
    assert.equal(it.scrolled.length, 3);
    it.leave();
});

test("opened again on a row of a short page, the panel is not left half folded", (context) => {
    // Steam scrolls from the top only as far as the row needs, over a few frames.
    context.mock.timers.enable({ apis: ["Date"], now: 50000 });
    const it = keptScroller();
    let inPage = true;
    it.scroller.querySelector = (what) => (what === ".gpfocus" ? { closest: (of) => (inPage && of === ".sr-tab-page" ? {} : null) } : null);
    const opened = (...scrolls) => {
        it.scrolled.length = 0;
        focus.notePanelShown();
        scrolls.forEach((to) => { context.mock.timers.tick(100); it.scroll(to); });
        return [...it.scrolled];
    };
    // Once, on its way there as well.
    assert.deepEqual(opened(0, 4, 10), [[22, "smooth"]]);
    assert.deepEqual(opened(10), [[22, "smooth"]]);
    // The row shows further down, or the menu has been open for a while.
    assert.deepEqual(opened(60), []);
    assert.deepEqual(opened(), []);
    context.mock.timers.tick(1000);
    it.scroll(10);
    assert.deepEqual(it.scrolled, []);
    // On the card or the tabs, which scroll for themselves.
    inPage = false;
    assert.deepEqual(opened(10), []);
    it.leave();
});

test("what is put in at the start of a pinned page pushes it down", () => {
    // Not kept in place by the browser, which would scroll the names away.
    const it = keptScroller();
    const anchor = (top) => { it.scroll(top); return it.scroller.style.overflowAnchor; };
    assert.deepEqual([anchor(0), anchor(22), anchor(60), anchor(300)], ["", "none", "none", ""]);
    anchor(22);
    it.leave();
    assert.equal(it.scroller.style.overflowAnchor, "");
});

test("behind another of the menu's side tabs nothing is measured, and it is once the panel shows", () => {
    // Without a layout there, everything is at 0; drawn all the same, twice a second while
    // recording. Scrolled to 300, where the card and the tabs' names are folded away.
    let hidden = true, block, resized;
    const given = {};
    const style = () => ({ position: "sticky", setProperty: (name, value) => { given[name] = value; } });
    const place = (shown) => () => (hidden ? { top: 0, bottom: 0 } : shown());
    const line = (height, inner) => ({ get offsetHeight() { return hidden ? 0 : height; }, firstElementChild: inner });
    const laid = (height, rest) => Object.defineProperty(rest, "offsetHeight", { get: () => (hidden ? 0 : height) });
    const scroller = { get scrollTop() { return hidden ? 0 : 300; }, scrollHeight: 2000, clientHeight: 500, style: style(),
        getBoundingClientRect: place(() => ({ top: 0 })), addEventListener() {}, removeEventListener() {}, scrollTo() {} };
    const view = { getComputedStyle: (node) => ({ overflowY: node === scroller ? "auto" : "visible" }),
        ResizeObserver: class { constructor(told) { resized = told; } observe() {} disconnect() { resized = null; } } };
    const card = { querySelector: (name) => (name === ".sr-record-title" ? line(24) : line(0, line(34))) };
    const top = laid(114, { ownerDocument: { defaultView: view }, parentElement: scroller, querySelector: () => card,
        getBoundingClientRect: place(() => ({ top: 50 - 300 })) });
    const row = laid(40, { style: style(), getBoundingClientRect: place(() => ({ top: row.style.position === "static" ? 126 - 300 : 104 })) });
    const room = { getBoundingClientRect: place(() => ({ bottom: 138 - 300 })) };
    const draw = () => {
        at = 0; effects = []; layoutEffects = [];
        const nodes = App().children;
        [block] = nodes;
        block.props.ref.current = top;
        nodes[1].props.ref.current = room;
        nodes.find((node) => node?.type === TabRow).props.rowRef.current = row;
        layoutEffects.filter((run) => /check\.current\(\)/.test(run) && !/shownTab/.test(run)).forEach((run) => run());
        effects.filter((run) => run.name === "measurePin").forEach((run) => run());
    };
    rememberState(state());
    // Built there: not pinned at 0, under Decky's title.
    draw();
    const leave = effects.find((run) => /ResizeObserver/.test(run))();
    draw();
    assert.equal(block.props.style, undefined);
    hidden = false;
    resized();
    draw();
    assert.equal(block.props.style.paddingTop, "50px");
    const folded = { ...given };
    assert.deepEqual([folded["--sr-card-fold"], folded["--sr-fold"]], ["1", "1"]);
    // Gone there and back: as they were left, and told anew before the panel is drawn.
    hidden = true;
    resized();
    draw();
    assert.deepEqual(given, folded);
    given["--sr-card-fold"] = "";
    hidden = false;
    resized();
    assert.deepEqual(given, folded);
    // Its height changes as the card folds: nothing to do then.
    given["--sr-card-fold"] = "";
    resized();
    assert.equal(given["--sr-card-fold"], "");
    leave();
    assert.equal(resized, null);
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
    const top = { offsetHeight: 114, ownerDocument: { defaultView: view }, parentElement: scroller, querySelector: () => null };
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
    assert.deepEqual(kbps.rgOptions.map((option) => option.label), ["160 kbps", "128 kbps"]);
    assert.equal(kbps.selectedOption, 160);
});

test("the video codec is shown where there is one to choose, with what it means under it", () => {
    const { nodes, named } = slots("display", state({}, { video_codec: "hevc" }));
    const menu = named.find((node) => node.props.id === "videoCodec").children[0].props;
    assert.deepEqual(menu.rgOptions, [{ data: "h264", label: "H.264" }, { data: "hevc", label: "HEVC" }]);
    assert.equal(menu.selectedOption, "hevc");
    assert.equal(menu.bottomSeparator, "none");
    const rows = nodes.filter((node) => node.type === "PanelSectionRow");
    const at = rows.findIndex((row) => all(row).some((node) => node.props.id === "videoCodec"));
    const note = all(rows[at + 1]).find((node) => node.props.divider !== undefined);
    assert.equal(note.children[0], "Smaller files at the same quality. Older devices and some video editors may not open them");
    const only = slots("display", state({ video_codecs: ["h264"] }));
    assert.equal(only.ids.includes("videoCodec"), false);
    // H.264 has nothing to tell: the line comes right under it, then the quality.
    const plain = slots("display", state());
    const plainRows = plain.nodes.filter((node) => node.type === "PanelSectionRow");
    const h264 = plainRows.findIndex((row) => all(row).some((node) => node.props.id === "videoCodec"));
    assert.equal(plain.named.find((node) => node.props.id === "videoCodec").children[0].props.bottomSeparator, "standard");
    assert.equal(all(plainRows[h264 + 1]).some((node) => node.props.id === "quality"), true);
});

test("HDR games are converted or kept, where both can be, with what goes with it", () => {
    const shown = (given) => {
        const { nodes, named, ids } = slots("display", given);
        const rows = nodes.filter((node) => node.type === "PanelSectionRow");
        const under = (id) => all(rows[rows.findIndex((row) => all(row).some((node) => node.props.id === id)) + 1]).find((node) => node.props.divider !== undefined);
        return { ids: ids.slice(ids.indexOf("fps") + 1), under, menu: named.find((node) => node.props.id === "hdrGames")?.children[0].props };
    };
    const converted = shown(state());
    assert.deepEqual(converted.menu.rgOptions, [{ data: "sdr", label: "Convert to SDR" }, { data: "hdr", label: "Record in HDR" }]);
    assert.deepEqual(converted.ids, ["hdrGames", "hdrPeak", "hdrPaperWhite"]);
    assert.match(converted.under("hdrGames").children[0], /^Colors look right/);
    assert.match(converted.under("hdrPeak").children[0], /eased off/);
    const kept = shown(state({}, { hdr_games: "hdr" }));
    assert.deepEqual(kept.ids, ["hdrGames", "hdrPeak"]);
    assert.equal(kept.menu.selectedOption, "hdr");
    assert.match(kept.under("hdrGames").children[0], /Saved in HEVC/);
    assert.match(kept.under("hdrPeak").children[0], /written in the file/);
    assert.equal(kept.under("hdrPeak").props.divider, false);  // the tab's end
    assert.deepEqual(shown(state({ hdr_games_choices: ["sdr"] })).ids, ["hdrPeak", "hdrPaperWhite"]);
    assert.deepEqual(shown(state({ hdr_games_choices: undefined })).ids, ["hdrPeak", "hdrPaperWhite"]);
    assert.deepEqual(shown(state({}, { method: "pw" })).ids, []);
    assert.equal(shown(state({ status: "recording", capturing: true, size: [1, 1] })).menu.disabled, true);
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
    const outer = (props) => TabRow({ tab: "display", onTab() {}, ...props });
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
    const row = TabRow({ tab: "display", onTab() {}, stickAt: 50 });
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
    const handler = (props) => all(TabRow({ tab: "display", onTab() {}, ...props }))
        .find((node) => node.props.fnScrollIntoViewHandler).props.fnScrollIntoViewHandler;
    let pinned = 0;
    assert.equal(handler({ stickAt: 50, pin: () => pinned++ })(), true);
    assert.equal(pinned, 1);
    // Before the panel has measured where they stay, they go with the record button, to the top.
    handler({ pin: () => pinned++ })();
    assert.equal(pinned, 1);
});

test("the default is marked in each list that opens, and not on the button", () => {
    const menus = (given) => ["display", "audio"].flatMap((tab) => slots(tab, given).named.filter((node) => node.props.menu))
        .map((slot) => { const item = slot.children[0]; return [item.props, item.type(item.props).props]; });
    const marked = (label) => typeof label === "string" && /\u00a0\(Default/.test(label);
    const drawn = menus(state({}, { original_colors: "always", quality: "preset_ultra", fps: 30, audio_kbps: 128 }));
    assert.deepEqual(drawn.map(([, props]) => props.rgOptions.filter((option) => marked(option.label)).map((option) => option.label)),
        [["KMS\u00a0(Default,\u00a0Recommended)"], ["Auto\u00a0(Default)"], ["H.264\u00a0(Default)"], ["High\u00a0(Default)"], ["No Limit\u00a0(Default)"], ["60 FPS\u00a0(Default)"], ["Convert to SDR\u00a0(Default)"],
            ["AAC\u00a0(Default)"], ["160 kbps\u00a0(Default)"]]);
    // The button draws the chosen one's own name, default or not.
    assert.deepEqual(drawn.map(([, props]) => props.renderButtonValue("x").children[0]),
        ["KMS", "Always", "H.264", "Ultra", "No Limit", "30 FPS", "Convert to SDR", "AAC", "128 kbps"]);
    // PipeWire chosen, KMS is still the one recommended.
    assert.deepEqual(menus(state({}, { method: "pw" }))[0][1].rgOptions.map((option) => option.label), ["KMS\u00a0(Default,\u00a0Recommended)", "PipeWire"]);
    for (const [given, props] of drawn) assert.equal(given.rgOptions.length, props.rgOptions.length);
    // Highest first, as the other lists.
    assert.deepEqual(drawn.at(-1)[1].rgOptions.map((option) => option.data), [160, 128]);
    // Nothing marked when the defaults are not told.
    const unknown = menus(state({ defaults: undefined }));
    assert.equal(unknown.some(([, props]) => props.rgOptions.some((option) => marked(option.label))), false);
});

test("the dropdowns are lower than Steam's and marked like the lists of buttons", async () => {
    const { MENU_STYLE } = await import("../../src/panel.ts");
    const { Chevron } = await import("../../src/shared.ts");
    const menus = ["display", "audio"].flatMap((tab) => slots(tab, state()).named.filter((node) => node.props.menu));
    assert.deepEqual(menus.map((node) => node.props.id), ["method", "original", "videoCodec", "quality", "maxHeight", "fps", "hdrGames", "audioCodec", "audioKbps"]);
    for (const slot of menus) {
        // The slot is what the style finds the row and the button by.
        assert.equal(focus.Slot(slot.props).props.className, "sr-menu");
        const item = slot.children[0];
        const drawn = item.type(item.props);
        assert.equal(drawn.type, "DropdownItem");
        assert.equal(drawn.props.label, item.props.label);
        const value = drawn.props.renderButtonValue("KMS");
        assert.equal(value.children[0], item.props.rgOptions.find((option) => option.data === item.props.selectedOption).label);
        assert.equal(value.children[1].type, Chevron);
    }
    // A control that opens no list is left as Steam draws it.
    const mic = slots("audio", state()).named.find((node) => node.props.id === "mic");
    assert.equal(focus.Slot(mic.props).props.className, undefined);
    // A 32 px button (20 px of text) in a 48 px row, and Steam's triangle put away.
    assert.match(MENU_STYLE, /\.sr-menu > div \{ padding-top: 8px !important; padding-bottom: 8px !important; \}/);
    assert.match(MENU_STYLE, /\.sr-menu \[role="combobox"\] \{ padding: 6px 12px !important; \}/);
    assert.match(MENU_STYLE, /\.sr-menu \[role="combobox"\] > div > svg \{ display: none; \}/);
    // Steam keeps the button to half the row, which cut the mark off a long choice (Convert to SDR).
    assert.match(MENU_STYLE, /\.sr-menu > div > :has\(\[role="combobox"\]\) \{ max-width: none !important; \}/);
    const page = slots("display", state()).nodes.find((node) => node.type === TabPage);
    assert.equal(page.children[0].children[0], MENU_STYLE);
});

test("the replay's button is beside the record card while there is something to save", (context) => {
    context.mock.timers.enable({ apis: ["Date"], now: 2000000 });
    const drawn = (replay, changes = {}) => {
        const { nodes } = slots("replay", state({ replay: { ...state().replay, ...replay }, ...changes }));
        const button = nodes.find((node) => node.type === ReplaySaveButton);
        const note = all(recordCard(nodes)).filter((node) => node.type !== "style").flatMap((node) => node.children).filter((child) => typeof child === "string");
        return { button: button && button.type(button.props), note: note[1] };
    };
    const text = (button) => all(button).flatMap((node) => node.children).filter((child) => typeof child === "string").join();
    for (const [replay, changes] of [["off"], ["waiting"], ["paused", { status: "recording", capturing: true, size: [1, 1] }]]) {
        assert.equal(drawn({ state: replay }, changes).button, undefined, replay);
    }
    // Beside a recording made of it as well, from its start until it is saved.
    for (const changes of [{}, { status: "starting" }, { status: "recording", capturing: true, size: [1, 1] }, { status: "saving" }]) {
        const { button } = drawn({ state: "on" }, changes);
        assert.deepEqual([text(button), button.props.style.width], ["Save", "48px"], changes.status);
    }
    assert.equal(drawn({ state: "waiting" }).note, "Ready · KMS · 60 FPS");
    const { button, note } = drawn({ state: "on" });
    assert.deepEqual([text(button), note, button.props.onOKActionDescription], ["Save", "KMS · 60 FPS", "Save Replay"]);
    // The two in one row, as the pad goes between them; the card there without the other too.
    for (const replay of ["off", "on"]) {
        const row = slots("replay", state({ replay: { ...state().replay, state: replay } })).nodes
            .find((node) => node.props["flow-children"] === "row" && all(node).some((child) => child.type?.name === "RecordCard"));
        assert.equal(row.children.filter(Boolean).length, replay === "on" ? 2 : 1);
    }
    // A press asks once something is kept, and not while a clip is saved.
    const presses = (replay) => { asked.length = 0; drawn(replay).button.props.onActivate(); return [...asked]; };
    context.mock.timers.tick(1000);
    assert.deepEqual(presses({ state: "on" }), ["save_replay"]);
    assert.deepEqual(presses({ state: "starting" }), []);
    drawn({ state: "on" }, { status: "recording", capturing: true, size: [1, 1] }).button.props.onActivate();
    assert.deepEqual(asked, ["save_replay"]);
    assert.deepEqual(presses({ state: "on", saving: true }), []);
    assert.equal(text(drawn({ state: "on", saving: true }).button), "Saving");
    // Nor an echoed press as the panel shows, as the record card's.
    focus.notePanelShown();
    assert.deepEqual(presses({ state: "on" }), []);
});

test("the replay can be of the game alone", () => {
    const toggle = (changes, prefs, more) => slots("replay", state({ replay: { ...state().replay, ...changes }, ...more }, prefs)).named
        .find((node) => node.props.id === "replayGameOnly")?.children[0].props;
    assert.deepEqual([toggle().checked, toggle({}, { replay_game_only: true }).checked, toggle({}, { method: "pw", replay_game_only: true }).checked], [false, true, true]);
    // A cursor has the whole screen kept with KMS only.
    assert.deepEqual(["kms", "pw"].map((method) => toggle({}, { method }).description.includes("while a mouse cursor shows")), [true, false]);
    // While the replay runs and while recording too: nothing begins anew.
    for (const [changes, more] of [[{}], [{ state: "on" }], [{ state: "on" }, { status: "recording", capturing: true, size: [1, 1] }]]) {
        asked.length = 0;
        const { disabled, onChange } = toggle(changes, {}, more);
        onChange(true);
        assert.deepEqual([asked, !!disabled], [["set_replay_game_only"], false]);
    }
    const says = (changes) => slots("replay", state({ replay: { ...state().replay, state: "waiting", ...changes } })).named
        .find((node) => node.props.id === "replay").children[0].props.description;
    assert.deepEqual([says({ behind: false }), says({ behind: true })], ["Recording starts when you run a game", "Recording starts when you go back to the game"]);
});

test("a clip of each achievement can be turned on, also while the replay runs", () => {
    const toggle = (prefs, more) => slots("replay", state({ replay: { ...state().replay, state: "on" }, ...more }, prefs)).named
        .find((node) => node.props.id === "replayAchievements")?.children[0].props;
    const before = globalThis.SteamClient;
    assert.equal(toggle(), undefined);  // a Steam that does not tell of them
    globalThis.SteamClient = { ...before, GameSessions: { RegisterForAchievementNotification: () => {} } };
    try {
        assert.deepEqual([toggle().checked, toggle({ replay_achievements: true }).checked], [false, true]);
        for (const more of [{}, { status: "recording", capturing: true, size: [1, 1] }]) {
            asked.length = 0;
            const { disabled, onChange } = toggle({}, more);
            onChange(true);
            assert.deepEqual([asked, !!disabled], [["set_replay_achievements"], false]);
        }
        const ids = slots("replay", state()).named.map((node) => node.props.id);
        assert.deepEqual(ids.slice(ids.indexOf("replayButtons")), ["replayButtons", "replayAchievements", "replayStore"]);
    } finally {
        globalThis.SteamClient = before;
    }
});

test("both shortcuts say what they do and how to keep the game from getting the buttons", () => {
    for (const [tab, id, start] of [["options", "shortcut", "Starts and stops recording with two buttons. Hold "], ["replay", "replayShortcut", "Saves a replay with two buttons. Hold "]]) {
        const { description } = slots(tab, state()).named.find((node) => node.props.id === id).children[0].props;
        const parts = description.children;
        assert.deepEqual([parts[0], ...parts.slice(1).map((part) => part.props?.name ?? part)],
            [start, "steam", " or ", "qam", " first to keep the game from getting them"]);
        assert.ok([parts[1], parts[3]].every((part) => part.type === ButtonGlyph));
    }
});

test("the replay's settings: the length in half minutes, then in whole ones", async (context) => {
    context.mock.timers.enable({ apis: ["setTimeout"] });
    const seconds = [30, 60, 90, 120, 150, 180, 210, 240, 270, 300, ...Array.from({ length: 15 }, (_, n) => 360 + n * 60)];
    const at = (kept) => slots("replay", state({ replay: { ...state().replay, seconds } }, { replay_seconds: kept }))
        .named.find((node) => node.props.id === "replaySeconds").children[0].props;
    const length = at(90);
    // By their place, as they are not all as far apart.
    assert.deepEqual([length.min, length.max, length.step, length.value], [0, 24, 1, 2]);
    assert.deepEqual([at(300).value, at(360).value, at(1200).value, at(77).value], [9, 10, 24, 0]);
    // The marks: where the handle is at that length, 12px from either end; the one chosen is lit.
    const marks = LengthMarks(at(600).description.props).children;
    assert.deepEqual(marks.map((mark) => [mark.children[1].children[0], Number(mark.props.style.left.match(/\* ([\d.]+)\)$/)[1]), mark.props.style.color]),
        [["30 sec", 0, undefined], ["5 min", 0.375, undefined], ["10 min", 0.5833, "#fff"], ["15 min", 0.7917, undefined], ["20 min", 1, undefined]]);
    assert.ok(all(length.label).some((node) => node.children[0] === "1 min 30 sec"));
    const told = [];
    answers.set_replay_seconds = (value) => { told.push(value); return new Promise(() => {}); };
    length.onChange(3);
    length.onChange(11);
    assert.deepEqual(told, []);
    context.mock.timers.tick(300);
    assert.deepEqual(told, [420]);
    delete answers.set_replay_seconds;
    // The switch is what was asked for; its note is what is going on.
    const notes = ["off", "waiting", "starting", "on", "paused"].map((now) => {
        const { label, checked, description } = slots("replay", state({ replay: { ...state().replay, state: now } }, { replay: now !== "off" })).named[1].children[0].props;
        assert.deepEqual([label, checked], ["Instant Replay", now !== "off"]);
        return description;
    });
    assert.equal(new Set(notes).size, 5);
    assert.equal(notes[3], "Recording · Saves up to 30 sec");
});

test("a slider shows what the backend kept, also where that is not what it was set to", async (context) => {
    context.mock.timers.enable({ apis: ["setTimeout"] });
    const at = (tab, id, given) => slots(tab, given).named.find((node) => node.props.id === id).children[0].props;
    const given = (changes, prefs) => state({ hdr_peak_range: [400, 1000], hdr_peak: 1000, ...changes }, { hdr_peak: null, ...prefs });
    globalThis.DFL.findSP = () => null;
    // The top follows the display: kept as none, and lower on another one.
    answers.set_hdr_peak = () => Promise.resolve(given());
    at("display", "hdrPeak", given()).onChange(1000);
    context.mock.timers.tick(300);
    await new Promise(setImmediate);
    assert.equal(at("display", "hdrPeak", given({ hdr_peak_range: [400, 600], hdr_peak: 600 })).value, 600);
    // Being recorded by then: refused.
    answers.set_custom_mbps = () => Promise.resolve(given());
    at("display", "customMbps", given()).onChange(40);
    assert.equal(at("display", "customMbps", given()).value, 10);
    context.mock.timers.tick(300);
    await new Promise(setImmediate);
    rememberState(given());
    assert.equal(at("display", "customMbps", given()).value, 10);
    delete answers.set_hdr_peak;
    delete answers.set_custom_mbps;
});

test("moving a slider does not turn the recording's time back", (context) => {
    context.mock.timers.enable({ apis: ["Date", "setTimeout"], now: 100000 });
    const time = (nodes) => all(recordCard(nodes)).map((node) => node.children?.[0]).find((text) => /^\d+:\d\d$/.test(text));
    const { nodes, named } = slots("replay", state({ status: "recording", capturing: true, size: [1280, 800], kbps: 12000, elapsed: 10, received_at: 100000 }));
    assert.equal(time(nodes), "00:10");
    // The panel's clock, a second on: what is shown between two polls.
    const clock = cells.lastIndexOf(100000);
    const later = (now) => { cells[clock] = now; at = 0; return time(all(App())); };
    context.mock.timers.setTime(100900);
    assert.equal(later(100900), "00:10");
    named.find((node) => node.props.id === "replaySeconds").children[0].props.onChange(3);
    assert.equal(later(101100), "00:11");
});

test("the microphone's switch follows the backend, which may find none", () => {
    assert.equal(slots("audio", state()).named.find((node) => node.props.id === "mic").children[0].props.controlled, true);
});

test("where the replay is kept is colored by how it suits, and said why", () => {
    const { suits: _, ...rest } = state().replay;
    const told = (store, suits, more = {}) => storeAdvice({ ...rest, suits, ...more }, store);
    const [good, possible, caution, bad] = ["#5fd38a", "#8b929a", "#ffc83d", "#ff7a7a"];
    const small = { memory: "good", ssd: "possible", auto: "good" };
    assert.deepEqual(told("memory", small), { color: good, head: "Recommended", why: ["Nothing is written to the disk"] });
    assert.deepEqual(told("ssd", small), { color: possible, head: "Possible", why: ["Memory is enough. The SSD would be written to at about 5.5 GB an hour"] });
    assert.deepEqual(told("auto", small), { color: good, head: "Recommended: using memory now", why: [] });
    // Little memory is free: on the SSD, though memory would hold it.
    assert.deepEqual(told("auto", small, { auto_place: "ssd" }).why, ["Writes about 5.5 GB an hour to the SSD while recording"]);
    const large = { memory: "bad", ssd: "good", auto: "good" };
    assert.deepEqual(told("memory", large, { memory_seconds: 169 }), { color: bad, head: "Not suitable", why: ["Memory holds only about the last 2 min 49 sec"] });
    assert.deepEqual(told("auto", large, { auto_place: "ssd" }).head, "Recommended: using the SSD now");
    const full = { memory: "caution", ssd: "bad", auto: "caution" };
    assert.deepEqual(told("auto", full), { color: caution, head: "Caution: using memory now",
        why: ["Heavy games may run short of memory", "Needs at least 2.9 GB free on the internal drive"] });
    const none = told("auto", { memory: "bad", ssd: "bad", auto: "bad" });
    assert.deepEqual([none.color, none.head, none.why.length], [bad, "The length is cut short: using memory now", 2]);
    // Too little to save one from memory: said once, with what that needs, and not of the SSD too.
    const short = { clip_room: 1.2 * 1024 ** 3 };
    assert.deepEqual(told("auto", full, short).why, ["Heavy games may run short of memory"]);
    assert.deepEqual(told("auto", { memory: "bad", ssd: "bad", auto: "bad" }, short).why.length, 1);
    assert.deepEqual(told("ssd", full, short).why, ["Needs at least 2.9 GB free on the internal drive"]);
    // The slider's three stretches, and its handle in the color of the one chosen.
    const slider = StoreSlider({ suits: full, store: "ssd", onChange: (store) => chosen.push(store) });
    const chosen = [];
    assert.deepEqual(["--sr-suit-0", "--sr-suit-1", "--sr-suit-2", "--sr-suit"].map((name) => slider.props.style[name]), [caution, caution, bad, bad]);
    const field = slider.children[1].props;
    assert.deepEqual([field.value, field.notchLabels.map(({ label }) => label)], [2, ["Memory", "Auto", "SSD"]]);
    field.onChange(0);
    assert.deepEqual(chosen, ["memory"]);
    // What a change does is said only while something is kept.
    const lines = (now) => StoreNote({ replay: { ...state().replay, state: now }, prefs: state().prefs }).children.filter(Boolean).map((node) => node.children[0]);
    assert.deepEqual(lines("waiting"), ["About 46 MB · 1280×800, 30 sec", "Recommended: using memory now"]);
    const last = (now, status) => slots("replay", state({ status, capturing: status === "recording", size: [1, 1], replay: { ...state().replay, state: now } }))
        .nodes.filter((node) => node.type === StoreNote).map((node) => node.type(node.props).children.filter(Boolean).at(-1).children[0])[0];
    assert.equal(last("on", "idle"), "Changing the length or the storage clears what is held and starts recording anew");
    // The recording made of it is not cut short for that.
    for (const status of ["recording", "saving"]) {
        assert.equal(last("on", status), "Changing the length or the storage clears what is held and starts anew once the recording ends");
    }
    assert.equal(last("paused", "recording"), "Recommended: using memory now");
    const room = (store, clip_room) => StoreNote({ replay: { ...state().replay, state: "waiting", clip_room }, prefs: { ...state().prefs, replay_store: store } })
        .children.filter(Boolean).map((node) => node.children[0]).filter((line) => line.startsWith("Saving a replay needs"));
    for (const store of ["memory", "auto"]) {
        assert.deepEqual(room(store, short.clip_room), ["Saving a replay needs at least 1.2 GB free on the internal drive"]);
        assert.deepEqual(room(store, 0), []);
    }
    assert.deepEqual(room("ssd", short.clip_room), []);
    assert.equal(lines("on").length, 3);
    // A clip that may not fit the save folder: said where it is kept.
    const fat = StoreNote({ replay: { ...state().replay, state: "waiting", fat32: true }, prefs: state().prefs }).children.filter(Boolean).at(-1);
    assert.deepEqual([fat.props.style.color, fat.children[0].startsWith("The save folder's drive is FAT32")], [caution, true]);
});
