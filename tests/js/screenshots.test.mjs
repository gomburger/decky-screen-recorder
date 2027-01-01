// Screenshots: Steam's own options that its settings leave out in game mode, what is
// saved of an HDR game (src/panel.ts), and what is told of each (src/watch.ts).

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, toasts } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
let cells = [], at = 0, effects = [];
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
    useLayoutEffect: () => {},
};
const stored = {};
globalThis.localStorage = { getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; } };

// Steam: its settings, the function that sets one, and who hears of its screenshots.
const settings = {};
const heard = new Set();
const Steam = {
    async set(name, value) {
        "SteamClient.Settings.SetSetting(";
        settings[name] = value;
    },
};
let looks = 0;
globalThis.settingsStore = { m_ClientSettings: settings };
globalThis.DFL = { findSP: () => null, findVar: (filter) => { looks++; return [null, 1, (a, b) => a + b, Steam.set].find(filter); } };
const GameSessions = { RegisterForScreenshotNotification: (hear) => { heard.add(hear); return { unregister: () => heard.delete(hear) }; } };
globalThis.SteamClient = { GameSessions };

const { DottedIcon } = await import("../../src/shared.ts");
const focus = await import("../../src/focus.ts");
const { App } = await import("../../src/panel.ts");
const steam = await import("../../src/steam-internals.ts");
const watch = await import("../../src/watch.ts");
const { STRINGS } = await import("../../src/strings.ts");
const text = STRINGS.en;

const all = (node) => (Array.isArray(node) ? node.flatMap(all)
    : node && typeof node === "object" ? [node, ...all(node.children ?? []), ...all(node.props.children ?? [])] : []);
const state = (choice = "gamescope") => ({
    status: "idle", capturing: false, elapsed: 0, error: "", output_dir: "/v", free_gb: 1, recordings: 0, recordings_bytes: 0,
    update: { installed: "1.3.0", version: "", checked: 1, step: "", check_error: "", error: "", busy: false }, defaults: { hdr_screenshots: "gamescope" },
    prefs: { method: "kms", quality: "preset_default", fps: 60, sounds: {}, shortcut_buttons: ["steam", "menu"], hdr_screenshots: choice },
});
// The group as the settings' tab has it: its controls by their slot's name, and its notes.
const drawn = (given = state()) => {
    stored["screen-recorder.tab"] = "options";
    cells = []; at = 0; effects = [];
    return again(given);
};
const again = (given = state()) => {
    at = 0; effects = [];
    watch.rememberState(given);
    if (cells.length) cells[0] = given;  // what the panel has from the backend
    const nodes = all(App());
    const slots = Object.fromEntries(nodes.filter((node) => node.type === focus.Slot && /^shot/.test(node.props.id)).map((node) => [node.props.id, node.children[0]]));
    const label = slots.shots?.children[0];
    const dots = label ? all(label.type({ ...label.props, children: label.children })).filter((node) => node.type === DottedIcon).map((node) => node.props.label) : [];
    const says = (words) => nodes.some((node) => node.children?.[0] === words);
    return { ids: Object.keys(slots), slots, dots, says, open: label?.props.open };
};
const settle = () => new Promise((resolve) => setTimeout(resolve));
// Runs the effects, for the one that looks at the folder; the rest need a page.
const looked = async () => {
    const asked = [];
    answers.screenshot_folder_problem = async (folder) => { asked.push(folder); return { problem: looked.problem }; };
    for (const run of effects) if (String(run).includes("screenshotFolderProblem")) run();
    await settle();
    return asked;
};

beforeEach(() => {
    for (const key of Object.keys(answers)) delete answers[key];
    Object.assign(settings, { save_uncompressed_screenshots: true, screenshots_path: "/home/deck/Pictures/" });
    delete stored["screen-recorder.screenshots"];
    looked.problem = "";
    toasts.length = 0;
});

test("the options for screenshots unfold under a button, and stay as they were left", () => {
    const folded = drawn();
    assert.deepEqual([folded.ids, folded.open], [["shots"], false]);
    folded.slots.shots.props.onClick();
    for (const open of [again(), drawn()]) assert.deepEqual([open.ids, open.open], [["shots", "shotCopies", "shotFolder", "shotHdr"], true]);
    again().slots.shots.props.onClick();
    assert.deepEqual([again().ids, drawn().ids], [["shots"], ["shots"]]);
});

test("a button is marked while what is under it is unfolded", async () => {
    const { MENU_STYLE } = await import("../../src/panel.ts");
    const marks = (given) => {
        drawn(given);
        at = 0; effects = [];
        return Object.fromEntries(all(App()).filter((node) => node.type === focus.Slot && ["shots", "tools", "shotFolder"].includes(node.props.id)).map((node) => {
            const label = node.children[0].children[0];
            return [node.props.id, label.type({ ...label.props, children: label.children }).props.className];
        }));
    };
    const tools = (open) => ({ ...state(), prefs: { ...state().prefs, tools: open } });
    assert.deepEqual(marks(tools(false)), { shots: undefined, tools: undefined });
    assert.deepEqual(marks(tools(true)), { shots: undefined, tools: "sr-unfolded" });
    stored["screen-recorder.screenshots"] = "open";
    // The folder's opens a window, and unfolds nothing.
    assert.deepEqual(marks(tools(false)), { shots: "sr-unfolded", shotFolder: undefined, tools: undefined });
    // A bar at the left, which Steam's white while it has focus takes the place of.
    assert.match(MENU_STYLE, /button:has\(> \.sr-unfolded\):not\(\.gpfocus\):not\(:hover\) \{ background-image: linear-gradient\(#1a9fff, #1a9fff\) !important; background-size: 3px 100% !important; background-repeat: no-repeat !important; \}/);
});

test("Steam's options are shown as Steam has them, and set there", async () => {
    stored["screen-recorder.screenshots"] = "open";
    assert.equal(drawn().slots.shotCopies.props.checked, true);
    drawn().slots.shotCopies.props.onChange(false);
    await settle();
    assert.equal(settings.save_uncompressed_screenshots, false);
    assert.equal(again().slots.shotCopies.props.checked, false);
    settings.screenshots_path = "/run/media/card";  // set elsewhere
    assert.deepEqual(again().slots.shotFolder.children[0].children, ["/run/media/card"]);
    await steam.setSteamSetting("screenshots_path", "/x");
    assert.equal(settings.screenshots_path, "/x");
    // Looked for among all of Steam's once.
    assert.equal(looks, 1);
});

test("an HDR game's screenshots are left to Steam, or one more is saved", async () => {
    stored["screen-recorder.screenshots"] = "open";
    const told = [];
    answers.set_hdr_screenshots = async (choice) => { told.push(choice); return state(choice); };
    for (const choice of ["gamescope", "plugin", "avif"]) {
        const shown = drawn(state(choice));
        const list = shown.slots.shotHdr;
        assert.equal(list.props.selectedOption, choice);
        // With Steam's own copies there, the folder gets those too.
        for (const copies of [true, false]) {
            settings.save_uncompressed_screenshots = copies;
            const says = (key) => drawn(state(choice)).says(text[key]);
            assert.deepEqual([says(`shots.hdr.${choice}.note.copies`), says(`shots.hdr.${choice}.note`)], [copies, !copies], choice);
        }
        assert.deepEqual(list.type(list.props).props.rgOptions.map(({ label }) => label), ["Steam Only\u00a0(Default)", "By Plugin", "Save as AVIF"]);
        list.props.onChange({ data: choice });
    }
    assert.deepEqual(told, ["gamescope", "plugin", "avif"]);
    await settle();
});

test("the highlights of what the plugin converts have a toggle of their own, also while recording", async () => {
    stored["screen-recorder.screenshots"] = "open";
    for (const choice of ["gamescope", "avif"]) assert.equal(drawn(state(choice)).ids.includes("shotHighlights"), false);
    const told = [];
    answers.set_hdr_screenshots_keep = async (enabled) => { told.push(enabled); return state("plugin"); };
    for (const [kept, note] of [[false, "off"], [true, "on"]]) {
        const given = { ...state("plugin"), status: "recording", capturing: true, size: [1, 1] };
        given.prefs.hdr_screenshots_keep = kept;
        given.prefs.hdr_paper_white = kept ? 203 : 300;  // the recordings', which it is not
        const shown = drawn(given);
        assert.deepEqual(shown.ids, ["shots", "shotCopies", "shotFolder", "shotHdr", "shotHighlights"]);
        const { checked, disabled, label, description, onChange } = shown.slots.shotHighlights.props;
        assert.deepEqual([checked, !!disabled, label, description], [kept, false, text["hdr.white"], text[`shots.keep.${note}.note`]]);
        onChange(!kept);
    }
    assert.deepEqual(told, [true, false]);
    await settle();
});

test("a folder nothing can be saved in is told, also while folded, where something is to be saved", async () => {
    looked.problem = "missing";
    drawn();
    assert.deepEqual(await looked(), ["/home/deck/Pictures/"]);
    assert.deepEqual(again().dots, [text["shots.folder.missing"]]);
    again().slots.shots.props.onClick();
    assert.deepEqual([again().dots, again().says(text["shots.folder.missing"])], [[], true]);
    // Nothing is saved there.
    settings.save_uncompressed_screenshots = false;
    assert.equal(again().says(text["shots.folder.missing"]), false);
    assert.equal(again(state("avif")).says(text["shots.folder.missing"]), true);
    looked.problem = "unwritable";
    again();
    await looked();
    assert.equal(again(state("avif")).says(text["shots.folder.unwritable"]), true);
    looked.problem = "";
    again();
    await looked();
    assert.equal(again(state("avif")).says(text["shots.folder.unwritable"]), false);
});

test("what Steam no longer lets be read or heard is left out", () => {
    stored["screen-recorder.screenshots"] = "open";
    delete settings.save_uncompressed_screenshots;
    assert.deepEqual(drawn().ids, ["shots", "shotFolder", "shotHdr"]);
    delete settings.screenshots_path;
    assert.deepEqual(drawn().ids, []);
    settings.save_uncompressed_screenshots = true;
    assert.deepEqual(drawn().ids, ["shots", "shotCopies"]);
    settings.screenshots_path = "/p";
    delete SteamClient.GameSessions;
    assert.deepEqual(drawn().ids, ["shots", "shotCopies", "shotFolder"]);
    assert.doesNotThrow(steam.watchScreenshots(() => {}, () => {}));
    SteamClient.GameSessions = GameSessions;
});

test("each screenshot of Steam's is told of as it begins and as it is written, by its copy's name", () => {
    const told = [];
    const stop = steam.watchScreenshots(() => told.push("begun"), (name) => told.push(name));
    const say = (strOperation, details) => heard.forEach((hear) => hear({ strOperation, details }));
    say("started");
    say("written", { strGameID: "2603881619", strUrl: "https://steamloopback.host/screenshots/2603881619/20261230_1.jpg?t=1" });
    say("deleted", {});
    assert.deepEqual(told, ["begun", "2603881619_20261230_1.jpg"]);
    stop();
    assert.equal(heard.size, 0);
});

test("one saved late in Steam's place, or not saved, raises one toast, with no recording running", async () => {
    const poll = (screenshot) => { watch.stateTold({ ...state(), screenshot }); };
    poll({ count: 3, what: "failed", file: "" });  // from before the plugin looked
    assert.deepEqual(toasts, []);
    poll({ count: 4, what: "late", file: "/p/a.png" });
    poll({ count: 4, what: "late", file: "/p/a.png" });
    poll({ count: 5, what: "failed", file: "" });
    const local = STRINGS[(await import("../../src/pure.ts")).pickLang(navigator.language)];
    assert.deepEqual(toasts, ["late", "failed"].map((what) => ({ title: local[`toast.shot.${what}`], body: local[`toast.shot.${what}.note`] })));
});
