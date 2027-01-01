// The player's dialog fitted between Steam's bars, and the release notes' as tall
// (fitPlayerDialog and fitDialogHeight in src/steam-internals.ts).

import assert from "node:assert/strict";
import { test } from "node:test";
import "./support/src-hooks.mjs";

globalThis.window = globalThis;
globalThis.SP_REACT = {};
globalThis.DFL = { findSP: () => null };

const { fitDialogHeight, fitPlayerDialog } = await import("../../src/steam-internals.ts");

// Deck's page (854x534 CSS px): a scroller between Steam's bars, the 660 px dialog in
// it with 26 px each side, and the video's holder inside.
function page(height) {
    const observers = [];
    const view = {
        innerWidth: 854,
        innerHeight: 534,
        getComputedStyle: (element) => element.computed,
        ResizeObserver: class {
            constructor(told) { this.told = told; this.watched = []; observers.push(this); }
            observe(element) { this.watched.push(element); }
            disconnect() { this.watched = []; }
        },
    };
    const document = { defaultView: view };
    const scroller = {
        ownerDocument: document, style: {}, clientHeight: height, clientWidth: 854,
        computed: { overflowY: "auto", paddingLeft: "24px", paddingRight: "24px" },
    };
    const dialog = {
        ownerDocument: document, parentElement: scroller, style: { width: "" }, classList: { contains: (name) => name === "DialogContent" },
        computed: { overflowY: "visible" },
        get offsetWidth() { return this.style.width ? parseFloat(this.style.width) : 660; },
    };
    const inner = {
        ownerDocument: document, parentElement: dialog, classList: { contains: () => false },
        computed: { overflowY: "visible" },
        get offsetWidth() { return dialog.offsetWidth - 52; },
    };
    const resize = (to) => {
        scroller.clientHeight = to;
        for (const observer of observers) if (observer.watched.includes(scroller)) observer.told();
    };
    return { scroller, dialog, inner, resize, observers };
}

test("the box follows the scroller as Steam's bottom bar comes in", () => {
    // Opened over a game: the bar comes a moment after the dialog (534, then 492 px).
    const { inner, resize } = page(534);
    const told = [];
    const fit = fitPlayerDialog(inner, () => 141, (box) => told.push(box));
    assert.equal(fit.box, 534 - 24 - 141);
    resize(494);
    resize(492);
    // As tall as when the bar was already in, as from the list.
    assert.deepEqual(told, [494 - 24 - 141, 492 - 24 - 141]);
    fit.restore();
});

test("a change of width alone is not fitted again", () => {
    const { inner, scroller, observers } = page(492);
    const told = [];
    fitPlayerDialog(inner, () => 141, (box) => told.push(box));
    scroller.clientWidth = 900;
    for (const observer of observers) observer.told();
    assert.deepEqual(told, []);
});

test("the dialog widens and narrows with the box, never below Steam's width", () => {
    // A wide screen (1500x844 at 1920x1080), where the dialog widens.
    const { inner, dialog, scroller, resize } = page(763);
    scroller.clientWidth = 1500;
    inner.ownerDocument.defaultView.innerWidth = 1500;
    inner.ownerDocument.defaultView.innerHeight = 844;
    const fit = fitPlayerDialog(inner, () => 153, () => {});
    assert.equal(dialog.style.width, `${Math.floor(586 * 1500 / 844 + 52)}px`);
    resize(600);
    assert.equal(dialog.style.width, `${Math.floor(423 * 1500 / 844 + 52)}px`);
    resize(300);
    assert.equal(dialog.style.width, "");
    fit.restore();
    assert.equal(dialog.style.width, "");
});

test("once put back, a resize is no longer heard", () => {
    const { inner, scroller, resize } = page(534);
    const told = [];
    const fit = fitPlayerDialog(inner, () => 141, (box) => told.push(box));
    fit.restore();
    resize(492);
    assert.deepEqual(told, []);
    assert.deepEqual([scroller.style.paddingTop, scroller.style.paddingBottom], [undefined, undefined]);
});

test("the player's dialog gives its padding to the video, the list keeps Steam's", () => {
    const { dialog, inner } = page(492);
    Object.assign(dialog.style, { paddingTop: "", paddingBottom: "" });
    const padding = () => [dialog.style.paddingTop, dialog.style.paddingBottom];
    let measured;
    const fit = fitPlayerDialog(inner, () => { measured = padding(); return 95; }, () => {});
    // Before it is measured.
    assert.deepEqual([measured, padding()], [["12px", "12px"], ["12px", "12px"]]);
    fit.restore();
    assert.deepEqual(padding(), ["", ""]);
    const list = fitPlayerDialog(inner);
    assert.deepEqual(padding(), ["", ""]);
    list.restore();
});

test("the release notes make their window as tall as the player's", () => {
    const { scroller, dialog, inner, resize, observers } = page(534);
    scroller.style = { paddingTop: "24px", paddingBottom: "24px" };
    let rest = 164;  // the title, the buttons and the dialog's own padding
    const notes = {
        ownerDocument: dialog.ownerDocument, parentElement: dialog, style: {}, scrollHeight: 1270,
        closest: (name) => { assert.equal(name, ".DialogContent"); return dialog; },
        get offsetHeight() { return Math.min(this.scrollHeight, parseFloat(this.style.maxHeight ?? "267")); },
    };
    Object.defineProperty(dialog, "offsetHeight", { get: () => rest + notes.offsetHeight });
    const undo = fitDialogHeight(notes);
    assert.equal(dialog.offsetHeight, 534 - 24 - 1);
    assert.deepEqual(scroller.style, { paddingTop: "12px", paddingBottom: "12px" });
    resize(492);
    assert.equal(dialog.offsetHeight, 492 - 24 - 1);
    // Two lines more to say under them.
    rest += 46;
    assert.ok(observers[0].watched.includes(dialog));
    observers[0].told();
    assert.equal(dialog.offsetHeight, 492 - 24 - 1);
    // Short notes: no taller than they are.
    notes.scrollHeight = 98;
    observers[0].told();
    assert.equal(dialog.offsetHeight, rest + 98);
    undo();
    assert.deepEqual([observers[0].watched, scroller.style], [[], { paddingTop: "24px", paddingBottom: "24px" }]);
    // Steam's dialog is another now.
    assert.equal(fitDialogHeight({ ...notes, closest: () => null, ownerDocument: inner.ownerDocument }), undefined);
});
