// The player (PlayerModal in src/player.ts): stepping with L1 and R1, and deleting
// the recording it shows.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";

globalThis.window = globalThis;
// Hooks enough to draw the player again with what it has set; effects never run.
let cells = [], at = 0;
const cell = (first) => { const i = at++; if (!(i in cells)) cells[i] = typeof first === "function" ? first() : first; return i; };
globalThis.SP_REACT = {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    useState: (first) => {
        const i = cell(first);
        return [cells[i], (next) => { cells[i] = typeof next === "function" ? next(cells[i]) : next; }];
    },
    useRef: (current) => cells[cell({ current })],
    useCallback: (fn) => fn,
    useEffect: (effect) => { effects.push(effect); },
    useLayoutEffect: (effect) => { layoutEffects.push(effect); },
};
let effects = [], layoutEffects = [];
globalThis.DFL = { findSP: () => null };

const { PlayerModal } = await import("../../src/player.ts");
const { HdrBadge } = await import("../../src/shared.ts");
const { answers } = await import("./support/fake-decky-api.mjs");
const { indexAfterDelete } = await import("../../src/pure.ts");
const { GamepadButton } = await import("./support/fake-decky-ui.mjs");

const all = (node) => (Array.isArray(node) ? node.flatMap(all)
    : node && typeof node === "object" ? [node, ...all(node.children ?? []), ...all(node.props.children ?? [])] : []);
const recordings = (count) => Array.from({ length: count }, (_, i) => ({ name: `Recording_2026122${i}-000000_kms.mp4` }));

// Draws the player as opened with props, again after each press.
const player = (props) => {
    const draw = () => {
        at = 0;
        const nodes = all(PlayerModal({ baseUrl: "/", ...props }));
        return {
            video: nodes.find((node) => node.type === "Focusable").props,
            options: nodes.filter((node) => node.props.role === "button").at(-1).props,
            // "2 / 3": the counter after the title.
            counter: nodes.find((node) => typeof node.children?.[0] === "string" && / \/ /.test(node.children[0])).children[0],
        };
    };
    return draw;
};

beforeEach(() => { cells = []; at = 0; });

test("L1 and R1 step with the options button focused too", () => {
    const draw = player({ items: recordings(3), index: 1 });
    const press = (props, button) => props.onButtonDown({ detail: { button } });
    const drawn = draw();
    assert.equal(drawn.options.onButtonDown, drawn.video.onButtonDown);
    press(draw().options, GamepadButton.BUMPER_RIGHT);
    assert.equal(draw().counter, "3 / 3");
    press(draw().options, GamepadButton.BUMPER_LEFT);
    press(draw().options, GamepadButton.BUMPER_LEFT);
    assert.equal(draw().counter, "1 / 3");
});

test("what went wrong with one recording is not told of the next", async () => {
    const items = recordings(3);
    const opened = [];
    let deleted = null;
    globalThis.DFL.showModal = (node) => opened.push(node);
    answers.get_state = async () => ({});
    answers.trim_points = async () => null;
    const draw = player({ items, index: 0, onDelete: (_, done) => { deleted = done; } });
    const told = () => { at = 0; return all(PlayerModal({ baseUrl: "/", items, index: 0 })).some((node) => node.children?.[0] === "This recording cannot be trimmed"); };
    const fail = async () => {
        draw().video.onMenuButton();
        opened.pop().props.onChoose("trim");
        await new Promise(setImmediate);
        assert.ok(told());
    };
    await fail();
    draw().video.onButtonDown({ detail: { button: GamepadButton.BUMPER_RIGHT } });
    assert.ok(!told());
    await fail();
    draw().video.onSecondaryButton();
    deleted();
    assert.ok(!told());
    delete answers.trim_points;
});

test("the player stays open on the next recording when one is deleted", () => {
    const items = recordings(3);
    let asked = null, closed = 0;
    const draw = player({ items, index: 1, closeModal: () => closed++, onDelete: (item, deleted) => { asked = [item.name, deleted]; } });
    draw().video.onSecondaryButton();
    // Asked first, over the player.
    assert.equal(asked[0], items[1].name);
    assert.equal(closed, 0);
    assert.equal(draw().counter, "2 / 3");
    // Gone: the one after it takes its place.
    asked[1]();
    assert.equal(closed, 0);
    assert.equal(draw().counter, "2 / 2");
    draw().video.onSecondaryButton();
    assert.equal(asked[0], items[2].name);
    // The last one: the one before it.
    asked[1]();
    assert.equal(draw().counter, "1 / 1");
    draw().video.onSecondaryButton();
    assert.equal(asked[0], items[0].name);
    // None left: the player closes.
    asked[1]();
    assert.equal(closed, 1);
});

test("an HDR recording can be watched in HDR, from a button and the options, where that is possible", async () => {
    const items = recordings(2), watched = [], opened = [];
    const infos = { [items[0].name]: { hdr: true }, [items[1].name]: {} };
    globalThis.DFL.showModal = (node) => opened.push(node);
    const isButton = (node) => node.props?.role === "button";
    // The buttons under the video, once what the backend says is in.
    const buttons = async (props, usable = true) => {
        cells = [];
        answers.viewer_usable = async () => usable;
        const draw = () => { at = 0; effects = []; return all(PlayerModal({ items, baseUrl: "/", infos, onWatch: (...args) => watched.push(args), ...props })); };
        draw();
        effects.filter((effect) => String(effect).includes("viewerUsable")).forEach((effect) => effect());
        await new Promise(setImmediate);
        return draw().filter(isButton);
    };
    for (const [props, usable] of [[{ index: 1 }], [{ index: 0 }, false], [{ index: 0, onWatch: undefined }]]) {
        assert.equal((await buttons(props, usable)).length, 1);
    }
    let closed = 0;
    const [hdr, options, ...rest] = await buttons({ index: 0, closeModal: () => closed++ });
    assert.equal(rest.length, 0);
    // Steam's badge itself, with no button around it.
    assert.deepEqual([hdr.type, hdr.children.map((node) => node.type)], ["Focusable", [HdrBadge]]);
    assert.equal(options.type, "Focusable");
    for (const { props } of [hdr, options]) assert.equal(props.onActivate, props.onClick);
    assert.ok(hdr.props["aria-label"] && hdr.props.onButtonDown && hdr.props["aria-label"] !== options.props["aria-label"]);
    // From where the video is, but anew at its end.
    const video = cells.find((held) => held && "current" in held);
    for (const [currentTime, duration, from] of [[12.5, 60, 12.5], [59.5, 60, 0]]) {
        let paused = 0;
        video.current = { currentTime, duration, pause: () => paused++ };
        hdr.props.onClick();
        const [item, at, close] = watched.pop();
        assert.deepEqual([item, at, paused, closed], [items[0], from, 1, 0]);
        close();
        assert.equal(closed, 1);
        closed = 0;
    }
    // Not for the next one, which is not in HDR.
    const shownNow = () => { at = 0; return all(PlayerModal({ items, baseUrl: "/", infos, onWatch() {}, index: 0 })).filter(isButton); };
    assert.equal(shownNow().length, 2);
    hdr.props.onButtonDown({ detail: { button: GamepadButton.BUMPER_RIGHT } });
    assert.equal(shownNow().length, 1);
    // First of the options too.
    options.props.onClick();
    cells = []; at = 0;
    const { type: Options, props } = opened[0];
    const chosen = all(Options(props)).filter((node) => node.type === "DialogButton");
    chosen[0].props.onClick();
    assert.equal(watched.length, 1);
    cells = []; at = 0;
    assert.equal(all(Options({ ...props, canWatch: false })).filter((node) => node.type === "DialogButton").length, chosen.length - 1);
});

test("the title tells HDR where there is no badge, and all of it fits", async () => {
    const items = recordings(1), infos = { [items[0].name]: { width: 1280, height: 800, fps: 60, hdr: true } };
    const props = { items, index: 0, baseUrl: "/", infos };
    const draw = (more) => { at = 0; effects = []; layoutEffects = []; return all(PlayerModal({ ...props, ...more })); };
    const part = (nodes) => nodes.find((node) => node.type === "span" && / FPS/.test(node.children?.[0] ?? ""));
    const text = (nodes) => part(nodes).children[0];
    const plain = " · KMS · 1280×800 · 60 FPS";
    assert.equal(text(draw({})), `${plain} · HDR`);
    for (const [usable, told] of [[async () => true, plain], [async () => false, `${plain} · HDR`], [async () => { throw new Error(); }, `${plain} · HDR`]]) {
        cells = [];
        answers.viewer_usable = usable;
        // Not told and taken back once the badge is there.
        assert.equal(text(draw({ onWatch() {} })), plain);
        effects.filter((effect) => String(effect).includes("viewerUsable")).forEach((effect) => effect());
        await new Promise(setImmediate);
        assert.equal(text(draw({ onWatch() {} })), told);
    }
    // As wide as its size makes it, in a line with room for 300 px of it.
    const nodes = draw({}), info = part(nodes), line = nodes.find((node) => node.children?.includes(info));
    const element = { style: {}, get offsetWidth() { return this.full * parseFloat(this.style.fontSize) / 16; } };
    info.props.ref.current = element;
    line.props.ref.current = { clientWidth: 300, get scrollWidth() { return Math.max(300, element.offsetWidth); } };
    const fit = layoutEffects.find((effect) => String(effect).includes("fittingSize"));
    for (const [full, size] of [[320, "14.75px"], [250, "16px"], [900, "11px"]]) {
        element.full = full;
        fit();
        assert.equal(element.style.fontSize, size);
    }
});

test("the place after a delete", () => {
    assert.equal(indexAfterDelete(1, 2), 1);
    assert.equal(indexAfterDelete(2, 2), 1);
    assert.equal(indexAfterDelete(0, 0), -1);
    assert.equal(indexAfterDelete(0, 3), 0);
});
