// Layer 6: the panel's tabs, under the record button.

import { Focusable, GamepadButton, NavEntryPositionPreferences } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { PANEL_BACKGROUND, PINNED_SHADOW, PinnedGroup, TopGroup, panelShownAt, panelTop } from "./focus";
import { ButtonGlyph, LineIcon, h, t } from "./shared";
import { playTabSound, takeSteamFocus } from "./steam-internals";

export const TABS = ["display", "audio", "options", "tools", "saved"];
// The tools only where they are asked for.
export const shownTabs = (tools: boolean) => TABS.filter((id) => id !== "tools" || tools);

// Six teeth, the same from every side: at 10.3 from the middle, with 7.4 between them.
const GEAR = "M9.47 5.05L9.68 1.96L14.32 1.96L14.53 5.05A7.4 7.4 0 0 1 16.76 6.33L19.53 4.98L21.85 8.99L19.29 10.72A7.4 7.4 0 0 1 19.29 13.28L21.85 15.01L19.53 19.02L16.76 17.67"
    + "A7.4 7.4 0 0 1 14.53 18.95L14.32 22.04L9.68 22.04L9.47 18.95A7.4 7.4 0 0 1 7.24 17.67L4.47 19.02L2.15 15.01L4.71 13.28A7.4 7.4 0 0 1 4.71 10.72L2.15 8.99L4.47 4.98L7.24 6.33A7.4 7.4 0 0 1 9.47 5.05z";

// For LineIcon.
const ICONS: Record<string, any[]> = {
    display: [["rect", { x: 2.5, y: 4, width: 19, height: 13, rx: 2 }], ["path", { d: "M8 21h8M12 17v4" }]],
    audio: [["path", { d: "M3.5 9.5h3.5L11.5 5.5v13l-4.5-4H3.5z" }], ["path", { d: "M15.5 9a4.2 4.2 0 0 1 0 6" }], ["path", { d: "M18.5 6a8.5 8.5 0 0 1 0 12" }]],
    options: [["path", { d: GEAR }], ["circle", { cx: 12, cy: 12, r: 3 }]],
    tools: [["path", { d: "M20.5 7.5a5.2 5.2 0 0 1-6.8 5.9L7 20.1a2.2 2.2 0 0 1-3.1-3.1l6.7-6.7a5.2 5.2 0 0 1 5.9-6.8l-2.9 2.9.6 3.4 3.4.6z" }]],
    saved: [["path", { d: "M21.5 18a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h4.6l2.2 3h8.2a2 2 0 0 1 2 2z" }]],
};

// No rounded corners: at Deck's 1.5 scale some of their half-clear pixels stayed on
// screen where the focus had been.
const STYLE = `
.sr-tabs { display: flex; gap: 2px; margin: -12px 16px 0; border-bottom: 1px solid rgba(255, 255, 255, 0.12); }
.sr-tab { flex: 1 1 0; min-width: 0; box-sizing: border-box; padding: 7px 0 5px; display: flex; flex-direction: column; align-items: center;
    gap: calc(4px * (1 - var(--sr-fold, 0)));
    color: #8b929a; border-bottom: 2px solid transparent; cursor: pointer; }
.sr-tab-side { flex: 0 0 20px; align-self: center; color: #8b929a; }
.sr-tab-label { max-width: 100%; font-size: 12px; font-weight: bold; line-height: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    flex: none; height: calc(14px * (1 - var(--sr-fold, 0))); opacity: calc(1 - var(--sr-fold, 0)); }
.sr-tab.sr-tab-on { color: #fff; border-bottom-color: #1a9fff; }
.sr-tab.gpfocus { color: #0e141b; background: #fff; }
.sr-tab-page { overflow-x: clip; }
.sr-tabs-cover { position: absolute; left: 0; right: 0; bottom: 100%; }`;

// What Steam's own tabs do: the next one's contents come in from its side. Theirs also
// push the last one's out, for 80 ms; here those are gone at once, so that focus never
// has both to go to.
const SLIDE_FROM = "40%";
const SLIDE = { duration: 320, easing: "cubic-bezier(0, 0, 0.1, 1)" };

// The tab last shown, across the panel's rebuilds and sessions.
const TAB_KEY = "screen-recorder.tab";
function loadTab() {
    try {
        // The audio tab was the microphone's before it had the sound's codec too.
        const saved = (localStorage.getItem(TAB_KEY) ?? "").replace(/^mic$/, "audio");
        return TABS.includes(saved) ? saved : TABS[0];
    }
    catch {
        return TABS[0];
    }
}

// As the panel shows, Steam puts focus somewhere by place before the control that
// opened a menu or modal has it back: that is no choice of a tab.
const FOCUS_GUARD_MS = 300;
const elements: Record<string, HTMLElement | null> = {};

// tabs: those that are shown (shownTabs). The first where the one last shown is not.
export function useTab(tabs: string[]): [string, (tab: string) => void] {
    const [last, setTab] = useState(loadTab);
    const tab = tabs.includes(last) ? last : tabs[0];
    const show = (next: string) => {
        setTab(next);
        try {
            localStorage.setItem(TAB_KEY, next);
        }
        catch {
            // Only a convenience; the first tab shows next time.
        }
    };
    // L1 and R1 anywhere in the panel, heard as Steam's DOM event on its div, as B is
    // (dropEchoedBack in focus.ts).
    useEffect(() => {
        const panel = panelTop;
        if (!panel) return undefined;
        const onButton = (event: any) => {
            const step = event.detail?.button === GamepadButton.BUMPER_LEFT ? -1
                : event.detail?.button === GamepadButton.BUMPER_RIGHT ? 1 : 0;
            if (!step) return;
            event.stopPropagation();
            event.preventDefault();
            const next = tabs[tabs.indexOf(tab) + step];
            playTabSound(!!next);
            if (!next || !elements[next]) return;
            // First, as the row focused now may go with its tab.
            takeSteamFocus(elements[next]);
            show(next);
        };
        panel.addEventListener("vgp_onbuttondown", onButton);
        return () => panel.removeEventListener("vgp_onbuttondown", onButton);
    }, [tab, tabs.length]);
    // The tab shown went (the tools, turned off), and the focus with it. Not as the
    // panel comes up, where Steam has yet to put it somewhere.
    const drawn = useRef(false);
    useEffect(() => {
        if (drawn.current && tab !== last && !panelTop?.ownerDocument?.querySelector(".gpfocus")) takeSteamFocus(elements[tab]);
        drawn.current = true;
    }, [tab]);
    return [tab, show];
}

// The shown tab's contents, under the tabs. Only a change of tab moves them, not the
// panel coming up or back from a menu.
// onTap: a finger lifted on them, not after dragging (a drag cancels the pointer).
// A touch puts focus on a row without the tabs on the way, as the gamepad has.
export function TabPage({ tab, onTap, children }: any) {
    const page = useRef<HTMLElement | null>(null);
    const last = useRef(tab);
    useLayoutEffect(() => {
        const step = TABS.indexOf(tab) - TABS.indexOf(last.current);
        last.current = tab;
        if (!step) return;
        page.current?.animate?.([
            { transform: `translateX(${step > 0 ? "" : "-"}${SLIDE_FROM})`, opacity: 0 },
            { transform: "none", opacity: 1 },
        ], SLIDE);
    }, [tab]);
    return h("div", { className: "sr-tab-page", onPointerUp: onTap }, h("div", { key: tab, ref: page }, children));
}

// The names and the gap above them, folded away as the panel scrolls on past where
// the tabs were pinned (--sr-fold, 0 to 1, set by the panel as it scrolls). The row
// keeps its place in the panel with a margin as tall as what is folded, so nothing
// under it moves but with the scrolling. The 4 px under the tabs is in that margin
// too: as their own, it collapsed into it, and the page jumped by it as they folded.
export const TAB_FOLD_PX = 18;
// As the names fold, the row also goes up to the record card over it, from where it
// stuck (the panel's 12 px under it) to right under it, the room between them going
// with it: the panel folds them over both, so what is under the row still moves with
// the scrolling.
export const TAB_GAP_FOLD_PX = 12;
export function foldTabs(row: any, fold: number) {
    row?.style?.setProperty?.("--sr-fold", String(fold));
}

// stickAt: where the row stays as the panel scrolls, under the record card pinned
// over it; null until the panel has measured where that is.
// stuck: it is there now, over what scrolls up. It then covers as much above it
// (cover, the room between it and the card, less what has folded), where what
// scrolls up would show.
// pin: scrolls them up to where they stay, for focus on them while pinned.
export function TabRow({ tabs, tab, onTab, stickAt = null, stuck = false, cover = 0, rowRef, pin }: any) {
    const [drawnAt] = useState(Date.now);
    const onFocus = (id: string) => {
        if (id !== tab && Date.now() - Math.max(drawnAt, panelShownAt) >= FOCUS_GUARD_MS) onTab(id);
    };
    // L1 and R1 at the ends, where the tools leave them room: with five tabs the names need it.
    const side = (name: string) => (tabs.length < TABS.length ? h("div", { key: name, className: "sr-tab-side", "aria-hidden": true }, h(ButtonGlyph, { name })) : null);
    // In a group as the record button's: the panel's top shows with the tabs.
    const style = stickAt === null ? { marginBottom: "4px" } : {
        position: "sticky", top: `calc(${stickAt}px - ${TAB_GAP_FOLD_PX}px * var(--sr-fold, 0))`, zIndex: 3, background: PANEL_BACKGROUND, ...(stuck ? { boxShadow: PINNED_SHADOW } : {}),
        marginBottom: `calc(4px + ${TAB_FOLD_PX}px * var(--sr-fold, 0))`,
    };
    return h("div", { ref: rowRef, style }, h("style", null, STYLE),
        stuck && cover > 0 ? h("div", { className: "sr-tabs-cover", style: { height: `max(0px, calc(${cover}px - ${TAB_GAP_FOLD_PX}px * var(--sr-fold, 0)))`, background: PANEL_BACKGROUND } }) : null,
        (stickAt !== null && pin ? (row: any) => PinnedGroup(pin, row) : TopGroup)(h(Focusable, {
        className: "sr-tabs",
        role: "tablist",
        "flow-children": "row",
        // From above and below to the tab that is shown, not to the nearest.
        navEntryPreferPosition: NavEntryPositionPreferences.PREFERRED_CHILD,
    }, side("l1"), tabs.map((id: string) => h(Focusable, {
        key: id,
        ref: (element: any) => { elements[id] = element; },
        className: id === tab ? "sr-tab sr-tab-on" : "sr-tab",
        role: "tab",
        "aria-selected": id === tab,
        preferredFocus: id === tab,
        noFocusRing: true,
        onGamepadFocus: () => onFocus(id),
        onActivate: () => onTab(id),
        onClick: () => onTab(id),
    },
        h(LineIcon, { shapes: ICONS[id] }),
        h("div", { className: "sr-tab-label" }, t(`tab.${id}`)))), side("r1"))));
}
