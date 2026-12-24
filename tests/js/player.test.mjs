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
    useEffect: () => {},
    useLayoutEffect: () => {},
};
globalThis.DFL = { findSP: () => null };

const { PlayerModal } = await import("../../src/player.ts");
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
            options: nodes.find((node) => node.type === "DialogButton").props,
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

test("the place after a delete", () => {
    assert.equal(indexAfterDelete(1, 2), 1);
    assert.equal(indexAfterDelete(2, 2), 1);
    assert.equal(indexAfterDelete(0, 0), -1);
    assert.equal(indexAfterDelete(0, 3), 0);
});
