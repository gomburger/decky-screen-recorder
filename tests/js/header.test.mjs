// The recording icon in Steam's header (addHeaderIcon in src/steam-internals.ts).

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import "./support/src-hooks.mjs";
import { answers, asked } from "./support/fake-decky-api.mjs";

globalThis.window = globalThis;
globalThis.document = { getElementById: () => "root" };
const element = (type, props, ...children) => ({ $$typeof: "element", type, key: props?.key ?? null,
    props: { ...props, ...(children.length ? { children: children.length > 1 ? children : children[0] } : {}) } });
globalThis.SP_REACT = { createElement: element, useState: (first) => [first, () => {}], useEffect: () => {},
    useRef: () => (ref = { current: null }), useLayoutEffect: (effect) => { leave = effect(); } };

// As Steam's: the header's children are the icons, the battery among them.
const Clock = () => "clock";
const Battery = (props) => ({ neverShowBatteryPercent: props.no });
const Header = (props) => props.visible === false ? null : element("Provider", { region: props.quickAccessHeader ? 1 : 0 },
    element("Bar", null, false, element("Fragment", null, element(Battery, { onClick: 1 }), element("Boundary", null, element(Clock)))));
let memo, fibers, ref, leave;
globalThis.DFL = {
    findVar: (filter) => [null, 1, { $$typeof: "memo", type: Clock }, memo].find(filter),
    getReactRoot: () => fibers,
};

const { addHeaderIcon } = await import("../../src/steam-internals.ts");
const { HeaderIcon, rememberState } = await import("../../src/watch.ts");
const icon = element("Icon", { key: "icon" });

beforeEach(() => {
    memo = { $$typeof: "memo", type: Header };
    const up = { elementType: memo, type: Header, alternate: { elementType: memo, type: Header } };
    fibers = { type: "App", child: { type: "Page", sibling: up } };
});

test("the icon is drawn left of the battery, the rest as before", () => {
    addHeaderIcon(icon);
    const bar = memo.type({}).props.children;
    const [, icons] = bar.props.children;
    const [first, second] = icons.props.children;
    assert.deepEqual(first.props.children, [icon, element(Battery, { onClick: 1 })]);
    assert.deepEqual(second, element("Boundary", null, element(Clock)));
    assert.equal(memo.type({ visible: false }), null);
});

test("added once more, as by another plugin, both are drawn", () => {
    const remove = addHeaderIcon(icon);
    addHeaderIcon(element("Other", null));
    const drawn = JSON.stringify(memo.type({}));
    assert.ok(drawn.includes('"Icon"') && drawn.includes('"Other"'));
    remove();
    assert.notEqual(memo.type, Header);  // the other's stays
});

test("headers already up take it too, and all is put back", () => {
    const remove = addHeaderIcon(icon);
    const { sibling } = fibers.child;
    for (const type of [memo.type, sibling.type, sibling.alternate.type]) assert.notEqual(type, Header);
    remove();
    for (const type of [memo.type, sibling.type, sibling.alternate.type]) assert.equal(type, Header);
});

test("a header without a battery, or none at all, stays as it is", () => {
    const Bare = (props) => props.quickAccessHeader ? null : element("Bar", null, element(Clock));
    memo.type = Bare;
    const remove = addHeaderIcon(icon);
    assert.deepEqual(memo.type({}), Bare({}));
    remove();
    fibers = undefined;
    addHeaderIcon(icon)();
    assert.equal(memo.type, Bare);
    memo = undefined;
    addHeaderIcon(icon)();
    const { findVar } = DFL;
    delete DFL.findVar;
    addHeaderIcon(icon)();
    DFL.findVar = findVar;
});

const press = (icon) => icon.type({ ...icon.props });

test("the icon shows while capturing, and pressing it stops the recording", () => {
    rememberState({ capturing: false });
    assert.equal(HeaderIcon(), null);
    rememberState({ capturing: true });
    const shown = press(HeaderIcon());
    assert.equal(shown.type, "Focusable");
    // Its dot blinks as Steam's: out and back three times in 9 s, then it stays.
    const [style, dot] = shown.props.children;
    assert.equal(dot.props.className, "sr-header-dot");
    assert.match(style.props.children, /\.sr-header-dot \{ animation: sr-header-blink 1\.5s cubic-bezier\(0\.5, 0, 1, 1\) 6 alternate; \}/);
    assert.match(style.props.children, /@keyframes sr-header-blink \{ from \{ opacity: 1; \} to \{ opacity: 0; \} \}/);
    asked.length = 0;
    answers.stop = () => Promise.reject(new Error("gone"));
    shown.props.onActivate();
    assert.deepEqual(asked, ["stop"]);
});

test("gone while focused, it leaves the focus to what is next to it", async () => {
    rememberState({ capturing: true });
    let focused = 0;
    const next = { focus: () => focused++ };
    for (const [classes, expected] of [["Panel", 0], ["gpfocus", 1]]) {
        press(HeaderIcon());
        ref.current = { classList: { contains: (name) => name === classes }, nextElementSibling: next };
        leave();
        await new Promise((done) => setTimeout(done, 5));
        assert.equal(focused, expected);
    }
});

test("while the replay keeps what is played, its icon saves it; a recording's goes first", () => {
    const label = (state) => { rememberState(state); const icon = HeaderIcon(); return icon && press(icon).props.onOKActionDescription; };
    // As an answer has it, and as an event does.
    assert.equal(label({ capturing: false, replay: { state: "on" } }), "Save Replay");
    assert.equal(label({ capturing: false, replay: "on" }), "Save Replay");
    for (const replay of ["off", "waiting", "starting", "paused"]) assert.equal(label({ capturing: false, replay }), null);
    assert.equal(label({ capturing: true, replay: "paused" }), "Stop and Save");
    rememberState({ capturing: false, replay: "on" });
    const shown = press(HeaderIcon());
    // It does not blink.
    assert.equal(shown.props.children[1].props.className, undefined);
    asked.length = 0;
    shown.props.onActivate();
    assert.deepEqual(asked, ["save_replay"]);
});
