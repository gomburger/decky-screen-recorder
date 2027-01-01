// dist/index.js loads, starts and stops, with stand-ins for what Decky and Steam put
// in the page.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const asked = [];
const connected = [];  // the plugin names @decky/api connected with
let watching = 0;      // registrations for Steam's settings changes
const listening = new Map();  // event -> listener
let shots = null;      // who hears of Steam's screenshots
let achievements = null;  // and of its achievements

globalThis.window = globalThis;
// What @decky/api connects through, as Decky's loader puts it in the page.
window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit = {
    connect: (version, name) => {
        connected.push(name);
        return {
            _version: version,
            callable: (name) => (...args) => {
                asked.push([name, ...args].join(" "));
                return new Promise(() => {});
            },
            addEventListener: (event, listener) => {
                listening.set(event, listener);
                return listener;
            },
            removeEventListener: (event) => listening.delete(event),
        };
    },
};
globalThis.DFL = {};
globalThis.SP_REACT = { createElement: (...parts) => parts, Fragment: "Fragment" };
globalThis.Audio = class {};
globalThis.SP_REACTDOM = {};
globalThis.settingsStore = { m_ClientSettings: { screenshots_path: "/p" } };
globalThis.SteamClient = {
    GameSessions: {
        RegisterForScreenshotNotification: (hear) => {
            shots = hear;
            return { unregister: () => { shots = null; } };
        },
        RegisterForAchievementNotification: (hear) => {
            achievements = hear;
            return { unregister: () => { achievements = null; } };
        },
    },
    System: {
        RegisterForSettingsChanges: () => {
            watching++;
            return { unregister: () => watching-- };
        },
    },
};

test("the plugin loads, starts and stops", async () => {
    const load = (await import("../../dist/index.js")).default;
    const plugin = load();
    // Decky finds the backend by the plugin's name, as plugin.json has it.
    const manifest = JSON.parse(readFileSync(new URL("../../plugin.json", import.meta.url), "utf8"));
    assert.deepEqual(connected, [manifest.name]);
    assert.equal(plugin.name, manifest.name);
    assert.equal(watching, 1);
    assert.deepEqual(asked, ["get_state"]);
    // The plugin itself listens, so that toasts come with the panel closed.
    assert.deepEqual([...listening.keys()], ["state_changed"]);
    // And hears of Steam's screenshots, which it passes on with their folder.
    shots({ strOperation: "started" });
    shots({ strOperation: "written", details: { strGameID: "7", strUrl: "a/b.jpg" } });
    assert.deepEqual(asked.slice(1), ["screenshot_started /p", "screenshot_written /p 7_b.jpg"]);
    // And of achievements: those reached in a game, not progress toward one.
    asked.length = 0;
    for (const [unAppID, bAchieved] of [[7, false], [0, true], [7, true], [2, true]]) achievements({ unAppID, nCurrentProgress: 1, nMaxProgress: 2, achievement: { strID: "a", bAchieved } });
    achievements({ unAppID: 7 });
    assert.deepEqual(asked.map((call) => call.trim()), ["achievement_reached", "achievement_reached"]);
    plugin.onDismount();
    assert.deepEqual([shots, achievements], [null, null]);
    assert.equal(listening.size, 0);
    assert.equal(watching, 0);
});
