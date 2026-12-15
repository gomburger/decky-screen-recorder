// dist/index.js loads, starts and stops, with stand-ins for what Decky and Steam put
// in the page.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const asked = [];
const connected = [];  // the plugin names @decky/api connected with
let watching = 0;      // registrations for Steam's settings changes
const listening = new Map();  // event -> listener

globalThis.window = globalThis;
// What @decky/api connects through, as Decky's loader puts it in the page.
window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit = {
    connect: (version, name) => {
        connected.push(name);
        return {
            _version: version,
            callable: (name) => () => {
                asked.push(name);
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
globalThis.SteamClient = {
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
    plugin.onDismount();
    assert.equal(listening.size, 0);
    assert.equal(watching, 0);
});
