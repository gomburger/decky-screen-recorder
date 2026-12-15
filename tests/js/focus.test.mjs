// Focus given through Steam's own navigation nodes.

import assert from "node:assert/strict";
import { test } from "node:test";
import "./support/src-hooks.mjs";

globalThis.window = globalThis;
globalThis.SP_REACT = {};
globalThis.DFL = { findSP: () => null };

const { takeSteamFocus } = await import("../../src/steam-internals.ts");

// An element in what Steam's Focusable draws: the context with its node is two levels up.
function drawn(node, asked) {
    const context = { memoizedProps: { value: node }, return: { memoizedProps: { value: { BTakeFocus: () => asked.push("outer") } } } };
    return {
        "__reactFiber$x": { memoizedProps: { value: "a slider's" }, return: { memoizedProps: null, return: context } },
        focus: () => asked.push("browser"),
    };
}

test("Steam's own node takes the focus, not the browser", () => {
    const asked = [];
    takeSteamFocus(drawn({ BTakeFocus: (source) => asked.push(source) }, asked));
    // As from an application. The browser's focus would go unheard where it already is.
    assert.deepEqual(asked, [2]);
});

test("the browser's focus where the node does not take it, or there is none", () => {
    const asked = [];
    takeSteamFocus(drawn({ BTakeFocus: () => false }, asked));
    takeSteamFocus({ focus: () => asked.push("plain") });
    takeSteamFocus(null);
    assert.deepEqual(asked, ["browser", "plain"]);
});

test("a row's button is what takes it", () => {
    const asked = [];
    const button = drawn({ BTakeFocus: () => asked.push("button") }, asked);
    takeSteamFocus({ querySelector: () => button, focus: () => asked.push("row") });
    assert.deepEqual(asked, ["button"]);
});
