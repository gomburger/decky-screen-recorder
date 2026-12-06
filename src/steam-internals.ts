// Layer 3: where the plugin reaches into Steam beyond Decky's public API, and what
// happens when a Steam update breaks each: the place to look first after one.
// Functions named without a module are here.
//
// SteamClient and Steam's globals
// - SteamClient.System.RegisterForSettingsChanges, with protobuf field 38
//   (display_colorgamut_labelset) read by hand (watchDisplaySettings): nothing is
//   reported, and the backend picks Native from the display's EDID, else the Deck model.
// - LocalizationManager.m_rgLocalesToUse (steamLocale): the browser's language, else English.
// - settingsStore.m_ClientSettings.gamescope_hdr_enabled (steamHdrEnabled, panel.ts):
//   the HDR brightness options show with Steam's HDR off too, as before.
// - LocalizationManager.LocalizeString("#Settings_HDR_Enable") (openHdrSettings):
//   the display settings open, with focus where Steam puts it.
// - Navigation.Navigate("/settings/display"), CloseSideMenus (openHdrSettings, panel.ts,
//   test-pattern.ts): the page does not open, or the Quick Access menu stays open.
//
// Steam's focus and React internals
// - FocusNavController's trees and a node's BTakeFocus (focusSettingRow): the settings
//   page stays at the top; nothing is focused for the user.
// - The __reactFiber$ key down to a navigation node's TakeFocus (takeSteamFocus): a
//   plain browser focus, so the highlight moves but the next d-pad press may not start there.
//
// Steam's DOM
// - The dialog around the player and the list: its scrolling ancestor and the
//   DialogContent class, 660 px wide (fitPlayerDialog, narrowDialog): Steam's own size and padding.
// - .deckyFilePicker and .Panel in Decky's folder picker (fitFilePicker): the picker
//   keeps its height, and on Deck's screen its top and bottom may be cut off.
// - findSP()'s page (guardOpenEcho in focus.ts; panel.ts; test-pattern.ts;
//   fitFilePicker): none, and echoed presses are not dropped, the picker is not
//   resized, and the test pattern is drawn in this plugin's own window.
// - vgp_onok and vgp_oncancel DOM events (guardOpenEcho, dropEchoedBack in focus.ts):
//   an echoed A may choose in a menu just opened, an echoed B may leave the panel.
// - visibilitychange on that page (focusOnceShown in focus.ts, panel.ts): focus is not
//   handed back after a menu, and the record button's guard counts from mount only.
// - The Quick Access scroller, found by its overflow style, and .gpfocus
//   (findScroller, resetPanelScroll in focus.ts; panel.ts): the panel may open
//   scrolled, and the status card is not pinned while recording.
//
// @decky/ui props its types do not list
// - Focusable's scrollIntoViewWhenChildFocused and fnScrollIntoViewHandler (TopGroup
//   in focus.ts): Steam's own scrolling, which may leave the status card cut off.

import { Navigation, findSP } from "@decky/ui";
import { setColorLabelset } from "./backend";
import { playerBoxMax, playerDialogWidth, readVarintFields } from "./pure";

export function steamLocale(): string {
    return window.LocalizationManager?.m_rgLocalesToUse?.[0] || navigator.language || "en";
}

// Steam's "Enable HDR" toggle in the display settings; undefined when unreadable.
export function steamHdrEnabled(): boolean | undefined {
    const value = window.settingsStore?.m_ClientSettings?.gamescope_hdr_enabled;
    return typeof value === "boolean" ? value : undefined;
}

// Steam's display settings, with gamepad focus on its "Enable HDR" toggle, which
// sits below the fold. Scrolling alone left focus at the top, so the first d-pad
// press scrolled back. The focus step uses Steam internals (FocusNavController's
// trees, a node's BTakeFocus); if the toggle is not found within 2 s, the page
// just stays open as it is.
const DISPLAY_SETTINGS_ROUTE = "/settings/display";
const HDR_FOCUS_WAIT_MS = 2000;

function focusSettingRow(label: string) {
    const context = window.FocusNavController?.GetActiveContext?.();
    for (const tree of context?.m_rgGamepadNavigationTrees || []) {
        const root = tree?.m_Root;
        const page = root?.m_element?.ownerDocument;
        const text = page && [...page.querySelectorAll("div")]
            .find((element) => element.childElementCount === 0 && element.textContent.trim() === label);
        if (!text) continue;
        // The deepest node holding the label is the setting's row.
        let found: any = null;
        const walk = (node: any, depth: number) => {
            if (!node || depth > 80) return;
            if (node.m_element?.contains(text)) found = node;
            (node.m_rgChildren || []).forEach((child: any) => walk(child, depth + 1));
        };
        walk(root, 0);
        if (found?.BTakeFocus?.()) return true;
    }
    return false;
}

export function openHdrSettings() {
    Navigation?.CloseSideMenus?.();
    Navigation?.Navigate?.(DISPLAY_SETTINGS_ROUTE);
    const label = window.LocalizationManager?.LocalizeString?.("#Settings_HDR_Enable");
    if (!label || label === "#Settings_HDR_Enable") return;
    const started = Date.now();
    const attempt = () => {
        let done = false;
        try {
            done = focusSettingRow(label);
        } catch (error) {
            console.warn("Screen Recorder: could not focus the HDR setting", error);
            return;
        }
        if (!done && Date.now() - started < HDR_FOCUS_WAIT_MS) setTimeout(attempt, 100);
    };
    setTimeout(attempt, 100);
}

// Give focus the way the controller would, through the navigation node Steam keeps
// for the element: a browser focus moves the highlight, but not where the next
// press of up or down starts from.
export function takeSteamFocus(element: any) {
    const target = element?.querySelector?.("button, [tabindex]") ?? element;
    if (!target) return;
    const fiberKey = Object.keys(target).find((key) => key.startsWith("__reactFiber$"));
    for (let fiber = fiberKey ? target[fiberKey] : null, level = 0; fiber && level < 30; fiber = fiber.return, level++) {
        for (let hook = fiber.memoizedState; hook && typeof hook === "object"; hook = hook.next) {
            const node = hook.memoizedState?.current;
            if (node && typeof node.TakeFocus === "function") {
                node.TakeFocus();
                return;
            }
        }
    }
    target.focus?.();
}

// Decky's folder picker is taller than game mode's screen (file list fixed at
// 320 px, 560 px in all for 534): the path bar and "use this folder" were cut off.
// While it is open from here, drop the modal's outer padding and shorten the list
// by what still overflows (measured 2026-11-19: list 210 px, nothing cut off).
const PICKER_FIT_ID = "screen-recorder-fit-list";
// An attribute, not a class: Steam rewrites the list's class when focus enters
// it ("gpfocuswithin"), which dropped a class and let the window grow again.
const PICKER_FIT_ATTR = "data-screen-recorder-fit";
const PICKER_WAIT_MS = 3000;

export function fitFilePicker(promise: any) {
    const page: any = findSP?.()?.window?.document;
    if (!page) return promise;
    const started = Date.now();
    const timer = setInterval(() => {
        const picker = page.querySelector(".deckyFilePicker");
        const list = picker && [...picker.querySelectorAll(".Panel")]
            .find((element: any) => page.defaultView.getComputedStyle(element).overflowY === "scroll");
        if (!list) {
            if (Date.now() - started > PICKER_WAIT_MS) clearInterval(timer);
            return;
        }
        clearInterval(timer);
        let scroller = picker;
        while (scroller && page.defaultView.getComputedStyle(scroller).overflowY !== "auto") scroller = scroller.parentElement;
        if (!scroller) return;
        scroller.style.paddingTop = "0px";
        scroller.style.paddingBottom = "0px";
        const over = scroller.scrollHeight - scroller.clientHeight;
        if (over <= 0) return;
        // !important wins over the list's own inline height (60vh).
        let style = page.getElementById(PICKER_FIT_ID);
        if (!style) {
            style = page.createElement("style");
            style.id = PICKER_FIT_ID;
            page.head.appendChild(style);
        }
        const height = Math.max(Math.floor(list.getBoundingClientRect().height - over - 2), 120);
        style.textContent = `[${PICKER_FIT_ATTR}] { height: ${height}px !important; }`;
        list.setAttribute(PICKER_FIT_ATTR, "");
    }, 100);
    const stop = () => clearInterval(timer);
    return promise.finally ? promise.finally(stop) : promise;
}
// Space kept between the player dialog and Steam's top and bottom bars.
const PLAYER_GAP = 12;
// Height of the player's dialog outside its video box, as the player last
// measured it (153 px at 1500x844). The album takes the player's width from it,
// so both are as wide even before the player has opened.
let playerFrame = 153;

// Steam's dialog is 660 px wide whatever the screen, which left a tall, narrow
// video box on wide, low-scale screens (1500x844 at 1920x1080: a 573x623 box).
// Widens the dialog holding `inner` until a video box can take the full height
// between Steam's bars at the screen's shape, within the scroller; never
// narrows it. Also brings the dialog to PLAYER_GAP from the bars: Steam pads its
// scroller by 24 px top and bottom, which kept the box 48 px short on Deck.
// `frameOf(dialog)` measures the dialog outside the video box; without it, the
// player's last measure is used. Returns the box's height and an undo, or null.
// Called from a layout effect, so the wider dialog is the first one painted.
// A short modal (the player's options) narrower than Steam's 660 px, until the
// function it returns puts the width back.
export function narrowDialog(inner: any, width: number) {
    let dialog = inner;
    while (dialog && !dialog.classList?.contains("DialogContent")) dialog = dialog.parentElement;
    if (!dialog) return undefined;
    const saved = dialog.style.width;
    dialog.style.width = `${width}px`;
    return () => { dialog.style.width = saved; };
}

export function fitPlayerDialog(inner: any, frameOf?: (dialog: any) => number) {
    let scroller = inner;
    while (scroller && scroller.ownerDocument.defaultView.getComputedStyle(scroller).overflowY !== "auto") {
        scroller = scroller.parentElement;
    }
    if (!scroller) return null;
    let dialog = inner;
    while (dialog && dialog !== scroller && !dialog.classList.contains("DialogContent")) {
        dialog = dialog.parentElement;
    }
    const saved = [scroller.style.paddingTop, scroller.style.paddingBottom];
    scroller.style.paddingTop = `${PLAYER_GAP}px`;
    scroller.style.paddingBottom = `${PLAYER_GAP}px`;
    const savedWidth = dialog && dialog !== scroller ? dialog.style.width : null;
    let box = 0;
    if (savedWidth !== null) {
        // offset sizes: unaffected by the dialog's opening animation, if any.
        const frame = frameOf ? frameOf(dialog) : playerFrame;
        if (frameOf) playerFrame = frame;
        // The scroller spans the space between Steam's bars. A fixed share of
        // the screen let the dialog run 13 px under the bottom bar at 1500x844.
        box = playerBoxMax(scroller.clientHeight, PLAYER_GAP, frame);
        const view = scroller.ownerDocument.defaultView;
        const style = view.getComputedStyle(scroller);
        const room = scroller.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const now = dialog.offsetWidth;
        const sides = now - inner.offsetWidth;
        const width = playerDialogWidth(box, view.innerWidth, view.innerHeight, sides, room);
        if (width > now) dialog.style.width = `${width}px`;
    }
    return {
        box,
        restore: () => {
            [scroller.style.paddingTop, scroller.style.paddingBottom] = saved;
            if (savedWidth !== null) dialog.style.width = savedWidth;
        },
    };
}

// Steam's system settings arrive as a serialized CMsgSystemManagerSettings.
// Field 38 is display_colorgamut_labelset: which end of the color vibrancy
// slider is Native. The backend reads that from the display's EDID first and
// uses this only without one. Settings updates may carry only the changed fields.
const LABELSET_FIELD = 38;

let settingsRegistration: any = null;
let sentLabelset: number | null = null;

export function unwatchDisplaySettings() {
    settingsRegistration?.unregister?.();
    settingsRegistration = null;
}

export function watchDisplaySettings() {
    try {
        settingsRegistration = SteamClient.System.RegisterForSettingsChanges((data: any) => {
            try {
                const labelset = readVarintFields(data)[LABELSET_FIELD];
                if (labelset === undefined || labelset === sentLabelset) return;
                sentLabelset = labelset;
                setColorLabelset(labelset).catch(() => {});
            }
            catch {
                // An unreadable message leaves the Steam Deck model fallback in place.
            }
        });
    }
    catch {
        settingsRegistration = null;
    }
}
