// HDR recordings in HDR, in a window of their own (src/viewer.ts and runShortcut in
// src/steam-internals.ts), with a stand-in for Steam's shortcuts.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, toasts } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
globalThis.SP_REACT = { createElement: (...parts) => parts };
const APP = 2572286323;
let steps, library, tell, stored, running, page, backs, hidden, next;
globalThis.localStorage = {
    getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; }, removeItem: (key) => { delete stored[key]; },
};
globalThis.collectionStore = {
    BIsHidden: (app) => hidden.has(app),
    SetAppsAsHidden: (apps, hide) => { for (const app of apps) hidden[hide ? "add" : "delete"](app); steps.push(hide ? "hide" : "unhide"); },
};
globalThis.appStore = { GetAppOverviewByAppID: (app) => library.get(app) };
globalThis.SteamUIStore = {
    get RunningApps() { return running.map((appid) => ({ appid })); },
    WindowStore: { GamepadUIMainWindowInstance: { get m_history() { return { location: { pathname: page } }; } } },
};
globalThis.DFL = { Navigation: { NavigateBack: () => { backs++; page = "/library/home"; } } };
const details = { strDisplayName: "", strShortcutLaunchOptions: "" };
let changed = () => {};
globalThis.SteamClient = {
    Apps: {
        // Steam names it by its program first.
        AddShortcut: async () => { const app = next++; library.set(app, { display_name: "true" }); steps.push("add"); return app; },
        SetShortcutName: (app, name) => { details.strDisplayName = name; setTimeout(() => library.set(app, { display_name: name }), 1); },
        SetShortcutExe: (app, exe) => { steps.push(exe); },
        SetShortcutLaunchOptions: (app, options) => { details.strShortcutLaunchOptions = options; changed(details); },
        RegisterForAppDetails: (app, told) => { changed = told; told({ ...details }); return { unregister: () => { changed = () => {}; } }; },
        RunGame: (game) => { steps.push(`run ${game}`); page = goes ? `/library/app/${BigInt(game) >> 32n}` : page; started(Number(BigInt(game) >> 32n)); },
        TerminateApp: () => steps.push("terminate"),
        RemoveShortcut: (app) => { library.delete(app); steps.push("remove"); },
    },
    GameSessions: { RegisterForAppLifetimeNotifications: (told) => { tell = told; return { unregister: () => { tell = null; } }; } },
};
let started = () => {}, goes = true;

const { removeViewers, tidyViewers, watchInHdr } = await import("../../src/viewer.ts");
const { STRINGS } = await import("../../src/strings.ts");
const { pickLang } = await import("../../src/pure.ts");
const text = STRINGS[pickLang(navigator.language)];
const failed = [{ title: text["watch_hdr"], body: text["watch_hdr.failed"] }];

beforeEach(() => {
    steps = []; library = new Map(); stored = {}; hidden = new Set(); next = APP; running = []; page = "/library/home"; backs = 0; toasts.length = 0;
    answers.start_viewer = async (...args) => { steps.push(args); return { exe: "/usr/bin/python3", options: "-I x" }; };
    answers.viewer_ended = async () => ({ name: "b.mp4", error: "" });
    // Another's session begins and ends meanwhile.
    started = (app) => { for (const [unAppID, bRunning] of [[app, true], [5, true], [5, false]]) tell({ unAppID, bRunning }); running = [app]; setTimeout(() => { running = []; tell({ unAppID: app, bRunning: false }); }, 20); };
});

const KEPT = "screen-recorder.viewer";
const kept = () => JSON.parse(stored[KEPT] ?? "[]");
const steam = (...methods) => (t) => {
    // Steam without what hides it.
    const was = { ...collectionStore };
    for (const method of methods) delete collectionStore[method];
    t.after(() => Object.assign(collectionStore, was));
};

test("a recording is shown by a shortcut that is made hidden", async () => {
    const watched = watchInHdr("a.mp4", 3.5, () => steps.push("close"));
    assert.equal(await watchInHdr("a.mp4", 0, () => steps.push("close twice")), null);
    assert.deepEqual(await watched, { name: "b.mp4", error: "" });
    // What its bar calls the buttons.
    const words = { play: "Play", pause: "Pause", seek: "Seek 5s", previous: "Previous", next: "Next", close: "Close" };
    // What is over it goes right before it comes.
    assert.deepEqual(steps, ["add", "hide", ["a.mp4", 3.5, APP, words], '"/usr/bin/python3"', "close", `run ${(BigInt(APP) << 32n) | 0x02000000n}`]);
    assert.deepEqual([kept(), [...library.keys()], toasts, backs, tell], [[APP], [APP], [], 1, null]);
});

// One made before.
const have = (app, name = "Screen Recorder", isHidden = true) => {
    library.set(app, { display_name: name });
    stored[KEPT] = JSON.stringify([...kept(), app]);
    if (isHidden) hidden.add(app);
    next = app + 1;
};
const pass = async (t, ms) => {
    for (; ms > 0; ms -= 50) {
        t.mock.timers.tick(50);
        await new Promise((done) => setImmediate(done));
    }
};

test("each after it uses the same shortcut, for as long as it is there", async () => {
    const watch = async () => {
        steps = [];
        await watchInHdr("a.mp4", 0, () => {});
        return steps.filter((step) => typeof step === "string" && /^(add|hide|unhide|remove|run)/.test(step)).map((step) => step.split(" ")[0]);
    };
    assert.deepEqual(await watch(), ["add", "hide", "run"]);
    assert.deepEqual(await watch(), ["run"]);
    hidden.clear();  // shown again by its user
    assert.deepEqual(await watch(), ["hide", "run"]);
    library.set(APP, { display_name: "A Game" });  // the number is another's by now
    assert.deepEqual(await watch(), ["add", "hide", "run"]);
    assert.deepEqual(kept(), [APP + 1]);
    library.delete(APP + 1);  // taken out by its user
    assert.deepEqual([await watch(), kept()[0]], [["add", "hide", "run"], APP + 2]);
});

test("none is left as the plugin goes", async () => {
    await watchInHdr("a.mp4", 0, () => {});
    running = [APP];  // but one that still runs, for the next load
    removeViewers();
    assert.deepEqual([kept(), hidden.size], [[APP], 1]);
    running = [];
    removeViewers();
    assert.deepEqual([stored, [...library.keys()], hidden.size, steps.slice(-2)], [{}, [], 0, ["unhide", "remove"]]);
});

test("where Steam cannot hide it, it is there only meanwhile", async (t) => {
    steam("SetAppsAsHidden", "BIsHidden")(t);
    await watchInHdr("a.mp4", 0, () => {});
    assert.deepEqual([steps.at(-1), stored, toasts], ["remove", {}, []]);
    collectionStore.SetAppsAsHidden = () => { throw new Error("changed"); };
    await watchInHdr("a.mp4", 0, () => {});
    assert.deepEqual([steps.at(-1), stored, toasts], ["remove", {}, []]);
});

test("one not hidden goes a little later where Steam takes it for running still", async (t) => {
    steam("SetAppsAsHidden")(t);
    const end = started;
    started = (app) => { end(app); setTimeout(() => { running = [APP]; }, 20); };
    const watched = watchInHdr("a.mp4", 0, () => {});
    await new Promise((done) => setTimeout(done, 5));
    answers.viewer_ended = async () => { await new Promise((done) => setTimeout(done, 15)); t.mock.timers.enable({ apis: ["setTimeout"] }); return { name: "a.mp4", error: "" }; };
    await watched;
    assert.equal(steps.at(-1).startsWith("run"), true);
    running = [];
    t.mock.timers.tick(3000);
    assert.deepEqual([steps.at(-1), stored], ["remove", {}]);
});

test("Steam is left where it is when it did not go to the shortcut's page", async () => {
    goes = false;
    await watchInHdr("a.mp4", 0, () => {});
    goes = true;
    assert.equal(backs, 0);
});

test("the shortcut's page is left while it begins, not only as it ends", async () => {
    let app;
    started = (which) => { app = which; };
    const watched = watchInHdr("a.mp4", 0, () => {});
    for (let i = 0; i < 100 && !backs; i++) await new Promise((done) => setTimeout(done, 10));
    assert.deepEqual([backs, page], [1, "/library/home"]);
    page = "/apprunning";  // over it from then on, and gone again at the end
    for (const bRunning of [true, false]) tell({ unAppID: app, bRunning });
    await watched;
    assert.equal(backs, 1);
});

test("where it is not possible nothing is closed, and it is told", async () => {
    answers.start_viewer = async () => null;
    assert.equal(await watchInHdr("a.mp4", 0, () => steps.push("close")), null);
    assert.deepEqual([steps, kept(), toasts], [["add", "hide"], [APP], failed]);
});

test("one that showed nothing is told, with the recording to go back to", async () => {
    answers.viewer_ended = async () => ({ name: "", error: "it did not start" });
    assert.deepEqual(await watchInHdr("a.mp4", 0, () => {}), { name: "a.mp4", error: "it did not start" });
    assert.deepEqual(toasts, failed);
});

test("one Steam does not start is given up", async (t) => {
    let ran;
    const begun = new Promise((done) => { ran = done; });
    started = ran;
    have(APP);
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const watched = watchInHdr("a.mp4", 0, () => steps.push("close"));
    await begun;
    t.mock.timers.tick(15000);
    assert.equal((await watched).name, "a.mp4");
    assert.equal(steps.at(-1), "terminate");
    assert.deepEqual(toasts, failed);
});

test("one watched right after another waits for Steam to let go of the shortcut", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
    have(APP);
    for (const [holds, watched] of [[600, APP], [5000, APP + 1]]) {
        running = [APP];
        steps = [];
        started = () => {};
        const ended = watchInHdr("a.mp4", 0, () => {});
        await pass(t, 500);
        assert.equal(steps.length, 0);
        await pass(t, holds - 500);
        if (holds < 3000) running = [];
        await pass(t, 200);
        assert.equal(steps.at(-1), `run ${(BigInt(watched) << 32n) | 0x02000000n}`);
        running = holds < 3000 ? [] : [APP];
        for (const bRunning of [true, false]) tell({ unAppID: watched, bRunning });
        await ended;
    }
    // One is enough, once Steam has let go of the other.
    assert.deepEqual([...library.keys()], [APP, APP + 1]);
    running = [];
    await pass(t, 3000);
    assert.deepEqual([[...library.keys()], kept(), [...hidden]], [[APP + 1], [APP + 1], [APP + 1]]);
});

test("as the plugin loads the hidden one stays, and any other goes, never another's", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const load = async (name, isHidden, ms = 12000) => {
        steps = []; stored = {}; library = new Map(); hidden = new Set();
        have(APP, name, isHidden);
        tidyViewers(true);
        await pass(t, ms);
        return [steps, kept()];
    };
    assert.deepEqual(await load("Screen Recorder", true), [[], [APP]]);
    // Not before Steam has had the time to know what is hidden.
    assert.deepEqual(await load("Screen Recorder", false, 11900), [[], [APP]]);
    hidden.add(APP);
    await pass(t, 200);
    assert.deepEqual([steps, kept()], [[], [APP]]);
    assert.deepEqual(await load("Screen Recorder", false), [["remove"], []]);
    assert.deepEqual(await load("A Game", false), [[], []]);
    // As the version before kept it; and one Steam does not know, not looked for for ever.
    library = new Map(); hidden = new Set(); stored = { [KEPT]: String(APP) }; steps = [];
    tidyViewers(true);
    await pass(t, 15000);
    library.set(APP, { display_name: "Screen Recorder" });
    await pass(t, 15000);
    assert.deepEqual([steps, stored], [[], { [KEPT]: `[${APP}]` }]);
    tidyViewers(true);
    await pass(t, 12000);
    assert.deepEqual([steps, stored], [["remove"], {}]);
});
