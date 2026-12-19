// Layer 5: where focus and scrolling go in the panel as it is rebuilt, and the
// echoed button presses it drops. The Steam behaviour this leans on is listed in
// steam-internals.ts.

import { ConfirmModal, Focusable, findSP } from "@decky/ui";
import { Fragment, useEffect } from "react";
import { h } from "./shared";
import { takeSteamFocus } from "./steam-internals";

// Steam scrolls a newly focused row into view smoothly on its own. The top group
// (status card, record button) scrolls to the very top instead, smoothly, so the
// card is never cut off. Steam's own scroll must stay out of that group: it can
// cancel a smooth scroll and jump at once when the target is far away (measured
// 2026-11-19: 251 -> 805 in one step). "force" with a handler makes Steam call
// only this handler there. No second call after 150 ms (Hangul IME Bridge 1.2.5
// needs one without "force"): here it restarted the smooth scroll near the end
// and dragged out the last 30 px for another 200 ms.
const SCROLL_EDGE_ATTR = "data-screen-recorder-scroll";
// The record card, pinned at the top of the panel, over the Quick Access panel's own
// background. Decky's title bar is transparent and lies over the first ~50 px of the
// scroller, so the pinned block reaches up to the scroller's top edge (padding as
// tall as its resting offset, the same amount of negative margin) and covers what
// scrolls behind the title too. No shadow of its own: at the top it showed under the
// card as a line. The tabs pinned under it bring one.
export const PANEL_BACKGROUND = "rgb(14, 20, 27)";
export const PINNED_SHADOW = "0 6px 8px -6px rgba(0, 0, 0, 0.6)";
export function pinnedTopStyle(offset: number) {
    return {
        position: "sticky",
        top: 0,
        zIndex: 3,
        paddingTop: `${offset}px`,
        marginTop: `${-offset}px`,
        background: PANEL_BACKGROUND,
    };
}

// The element that scrolls the Quick Access panel; also while all of it fits (any).
export function findScroller(element: any, any = false) {
    const view = element?.ownerDocument?.defaultView;
    for (let node = element?.parentElement; node && view; node = node.parentElement) {
        const overflow = view.getComputedStyle(node).overflowY;
        if ((overflow === "auto" || overflow === "scroll") && (any || node.scrollHeight > node.clientHeight)) return node;
    }
    return null;
}

// A plain div carries the marker: Steam rewrites the class of its focusable
// nodes when focus moves, but leaves this div alone.
let topGroupElement: any = null;

// Decky's plugin list and a plugin's page share the Quick Access tab's scroller,
// so the page opened as far down as the list had been scrolled to reach it
// (measured 2026-11-19: 78 px, the status card half hidden).
export let panelTop: any = null;
// Once, at 0 ms, was enough (also in Hangul IME Bridge, user confirmed).
export function resetPanelScroll() {
    const timer = setTimeout(() => {
        // Leave it if Steam has put focus on a row below the status card.
        const focused = panelTop?.parentElement?.querySelector(".gpfocus");
        if (focused && !focused.closest(`[${SCROLL_EDGE_ATTR}="top"]`)) return;
        const scroller = findScroller(panelTop);
        if (scroller) scroller.scrollTop = 0;
    }, 0);
    return () => clearTimeout(timer);
}

// B closing a dropdown or a modal reaches the panel once more as it shows again
// (32 and 43 ms after it, measured 2026-11-19), and Decky took it as Back to the
// plugin list. It is dropped as Steam's vgp_oncancel DOM event on the panel's
// div, not with a Focusable around the panel: an extra nav node there changes
// where Steam puts focus back after a modal (AdGuard VPN 0.8.2).
const echoGuarded = new WeakSet();

function dropEchoedBack(event: any) {
    if (Date.now() - panelShownAt >= MENU_ECHO_MS) return;
    // What a Focusable's onCancelButton does when it handles the button.
    event.stopPropagation();
    event.preventDefault();
}

function panelRef(element: any) {
    panelTop = element;
    if (element && !echoGuarded.has(element)) {
        echoGuarded.add(element);
        element.addEventListener("vgp_oncancel", dropEchoedBack);
    }
}

export function ScrollPanel(...children: any[]) {
    return h("div", { ref: panelRef }, ...children);
}

// The status card and the record button: focus here shows the top of the panel.
export function TopGroup(...children: any[]) {
    return h("div", {
        [SCROLL_EDGE_ATTR]: "top",
        ref: (element: any) => { topGroupElement = element; },
    }, h(Focusable, {
        "flow-children": "column",
        scrollIntoViewWhenChildFocused: "force",
        fnScrollIntoViewHandler: () => {
            findScroller(topGroupElement)?.scrollTo({ top: 0, behavior: "smooth" });
            return true;
        },
    }, ...children));
}

// The tabs while they are pinned: focus there shows them pinned, with the start of
// their page under them (scrollUp), and not the top of the panel.
export function PinnedGroup(scrollUp: () => void, ...children: any[]) {
    return h("div", { [SCROLL_EDGE_ATTR]: "top" }, h(Focusable, {
        "flow-children": "column",
        scrollIntoViewWhenChildFocused: "force",
        fnScrollIntoViewHandler: () => {
            scrollUp();
            return true;
        },
    }, ...children));
}

// The saved info and its buttons, with no Focusable around them: as a group,
// Steam put focus back on its first row after the recordings modal instead of
// the button that opened it (measured 2026-11-20).
export function ScrollGroup(...children: any[]) {
    return h(Fragment, null, ...children);
}

// A dropdown's menu or a modal hides the Quick Access menu, and the panel is taken
// down and built anew; Steam then focuses something else. The control that opened
// it takes focus back once the page shows.
export let menuOpenId: any = null;
export let menuOpenedAt = 0;
// Where the panel was scrolled when that menu or modal opened. The rebuilt panel
// starts at the top; it goes back here before it is first drawn, so it does not
// show the top and then jump.
export let menuScrollTop: number | null = null;

export function forgetMenu() {
    menuOpenId = null;
    menuOpenedAt = 0;
    menuScrollTop = null;
}

// The return from a long modal counts from now.
export function restartMenuReturn() {
    menuOpenedAt = Date.now();
}

export function notePanelShown() {
    panelShownAt = Date.now();
}

export function markMenuOpen(id: string) {
    menuOpenId = id;
    menuOpenedAt = Date.now();
    menuScrollTop = findScroller(slotElements[id])?.scrollTop ?? null;
}
export const MENU_RETURN_MS = 60000;
// Steam itself puts focus back on the opener as the page shows (2 ms after it,
// measured 2026-11-20, once no Focusable wrapped the panel or the saved group);
// this one try is a fallback and changes nothing then.
const FOCUS_SETTLE_MS = 20;
// The press that closes a dropdown's menu reaches the panel once more as it shows
// again; on the dropdown it would open the menu again. No hand presses that soon.
export let menuReturnedAt = 0;
export const MENU_ECHO_MS = 150;
// The same echo can land on whatever Steam focuses first when the panel shows or
// is built anew, which is the record button; in a game it came later than
// MENU_ECHO_MS and started a recording. The record button ignores presses this
// soon after the panel shows, mounts or gets a dropdown's focus back.
export let panelShownAt = 0;
export const RECORD_GUARD_MS = 150;
export const slotElements: Record<string, any> = {};

// The A that opens a dropdown or a modal can reach it once more as it appears and
// press what it focused first (closing the menu on its current choice, pausing the
// player). As in AdGuard VPN 0.8.2: an A within 150 ms of the menu or modal
// appearing is dropped, caught first in the page it is drawn in. B and touch are
// left alone; the B that closes one is handled on the panel's side.
let modalShownAt = 0;
const OPEN_ECHO_MS = 150;
const OPEN_GUARD_MS = 1500;

export function markModalShown() {
    modalShownAt = Date.now();
}

export function guardOpenEcho() {
    let page;
    try {
        page = findSP?.()?.document;
    }
    catch {
        page = null;
    }
    if (!page) return;
    modalShownAt = Date.now();
    const dropEcho = (event: any) => {
        if (Date.now() - modalShownAt >= OPEN_ECHO_MS) return;
        event.stopPropagation();
        event.preventDefault();
    };
    page.addEventListener("vgp_onok", dropEcho, true);
    // Long enough for the menu or modal to appear; the check above does the timing.
    setTimeout(() => page.removeEventListener("vgp_onok", dropEcho, true), OPEN_GUARD_MS);
}

// Steam's ConfirmModal; this notes when it appears and passes everything on.
export function GuardedConfirmModal(props: any) {
    useEffect(markModalShown, []);
    return h(ConfirmModal, props);
}

// The rebuilt panel starts at the top. Steam scrolls to a row only when focus
// moves to it; when Steam has already put focus back on this row by position,
// TakeFocus changes nothing and the row stayed out of sight (measured
// 2026-11-19: scrollTop 0 after TakeFocus on the focused row, 546 when focus
// came from the record button).
function showInPanel(element: any) {
    const scroller = findScroller(element);
    if (!element || !scroller) return;
    const box = element.getBoundingClientRect();
    const view = scroller.getBoundingClientRect();
    if (box.top >= view.top && box.bottom <= view.bottom) return;
    element.scrollIntoView({ block: "center", behavior: "auto" });
}

// Once the page shows, Steam picks where focus goes; this comes just after it.
export function focusOnceShown(element: any) {
    const page = element?.ownerDocument;
    if (!page) return undefined;
    let timer: any = null;
    const focusSoon = () => {
        menuReturnedAt = Date.now();
        panelShownAt = Date.now();
        timer = setTimeout(() => {
            takeSteamFocus(element);
            showInPanel(element);
        }, FOCUS_SETTLE_MS);
    };
    const onShown = () => {
        if (page.visibilityState !== "visible") return;
        page.removeEventListener("visibilitychange", onShown);
        focusSoon();
    };
    if (page.visibilityState === "visible") focusSoon();
    else page.addEventListener("visibilitychange", onShown);
    return () => {
        page.removeEventListener("visibilitychange", onShown);
        clearTimeout(timer);
    };
}

// What a dropdown's slot is called, for the panel's styles.
export const MENU_SLOT = "sr-menu";

// Wraps a control so it can get focus back. For a dropdown, a press is taken as
// opening its menu, and the echoed press after the menu closes is dropped.
export function Slot({ id, menu, children }: any) {
    const onClickCapture = menu ? (event: any) => {
        if (Date.now() - menuReturnedAt < MENU_ECHO_MS) {
            event.stopPropagation();
            event.preventDefault();
            return;
        }
        markMenuOpen(id);
        guardOpenEcho();
    } : undefined;
    return h("div", { ref: (element: any) => { slotElements[id] = element; }, className: menu ? MENU_SLOT : undefined, onClickCapture }, children);
}
