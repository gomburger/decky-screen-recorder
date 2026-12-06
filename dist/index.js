const manifest = {"name":"Screen Recorder"};
const API_VERSION = 2;
const internalAPIConnection = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit;
if (!internalAPIConnection) {
    throw new Error('[@decky/api]: Failed to connect to the loader as as the loader API was not initialized. This is likely a bug in Decky Loader.');
}
let api;
try {
    api = internalAPIConnection.connect(API_VERSION, manifest.name);
}
catch {
    api = internalAPIConnection.connect(1, manifest.name);
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version 1. Some features may not work.`);
}
if (api._version != API_VERSION) {
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version ${api._version}. Some features may not work.`);
}
const callable = api.callable;
const addEventListener = api.addEventListener;
const removeEventListener = api.removeEventListener;
const toaster = api.toaster;
const openFilePicker = api.openFilePicker;
const definePlugin = (fn) => {
    return (...args) => {
        return fn(...args);
    };
};

// Layer 2: the calls main.py answers, through @decky/api.
const getState = callable("get_state");
const clearError = callable("clear_error");
const remountSaveFolder = callable("remount_save_folder");
const retryRgb10 = callable("retry_rgb10");
const setMethod = callable("set_method");
const setQuality = callable("set_quality");
const setCustomMbps = callable("set_custom_mbps");
const setHdrPeak = callable("set_hdr_peak");
const setHdrPaperWhite = callable("set_hdr_paper_white");
const setFps = callable("set_fps");
const setKmsOriginalColor = callable("set_kms_original_color");
const setColorLabelset = callable("set_color_labelset");
const setMic = callable("set_mic");
const setMicMode = callable("set_mic_mode");
const setMicMono = callable("set_mic_mono");
const setCloseOnStart = callable("set_close_on_start");
const startRecording = callable("start");
const stopRecording = callable("stop");
const startComparison = callable("compare");
const setOutputDir = callable("set_output_dir");
const listRecordings = callable("list_recordings");
const deleteLeftover = callable("delete_leftover");
const deleteRecording = callable("delete_recording");
const transferRecordings = callable("transfer_recordings");
const cancelTransfer = callable("cancel_transfer");
const listDrives = callable("list_drives");
const mountDrive = callable("mount_drive");
// The event main.py sends as the state changes (it has the same name).
const STATE_EVENT = "state_changed";
// Decky's API 1 has no events: there, everything is asked for on timers. Where it
// has them, the backend still may not send them (the state's "events"), and what
// is counted on is both (watch.ts).
const eventsHeard = () => typeof addEventListener === "function";
// Listen to state changes, until the function it returns is called.
function listenState(handle) {
    if (!eventsHeard())
        return () => { };
    const listener = addEventListener(STATE_EVENT, handle);
    return () => removeEventListener(STATE_EVENT, listener);
}

// Layer 1: calculations with no Steam, Decky or React in them. Tested by
// tests/js/pure.test.mjs, which runs this file as it is.
// A state with the slider values still on their way to the backend put over its own.
function withPendingPrefs(next, pendingPrefs) {
    if (!next?.prefs || !Object.keys(pendingPrefs).length)
        return next;
    const result = { ...next, prefs: { ...next.prefs, ...pendingPrefs } };
    if ("custom_mbps" in pendingPrefs && next.prefs.quality === "custom") {
        const kbps = pendingPrefs.custom_mbps * 1000;
        result.preview_kbps = { 800: kbps, 1080: kbps };
    }
    return result;
}
// Korean for a Korean locale, English for every other one.
function pickLang(locale) {
    return String(locale).toLowerCase().startsWith("ko") ? "ko" : "en";
}
// The text in the given language, else in English, else the key itself.
function translate(strings, lang, key, values) {
    let text = strings[lang]?.[key] ?? strings.en[key] ?? key;
    for (const [name, value] of Object.entries(values || {})) {
        text = text.replace(`{${name}}`, String(value));
    }
    return text;
}
function formatTime(seconds) {
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const pad = (value) => String(value).padStart(2, "0");
    return hours ? `${hours}:${pad(minutes % 60)}:${pad(seconds % 60)}` : `${pad(minutes)}:${pad(seconds % 60)}`;
}
function mbps(kbps) {
    return String(Math.round(kbps / 100) / 10);
}
function basename(path) {
    return String(path).split("/").pop();
}
function recordingLabel(item) {
    // Recording_20261119-042029_kms.mp4 -> 2026-11-19 04:20:29 · KMS
    const match = /^Recording_(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})_(.+)\.mp4$/.exec(item.name);
    if (!match)
        return item.name;
    const [, y, mo, d, hh, mm, ss, kind] = match;
    const method = { kms: "KMS", pw: "PipeWire" }[kind] ?? kind;
    return `${y}-${mo}-${d} ${hh}:${mm}:${ss} · ${method}`;
}
function sizeLabel(bytes) {
    return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}
// A recording's size and set frame rate from the backend's meta: "2560×1440 · 60 FPS".
// 59.94 shows as 60, as Steam and the panel do; a missing part is left out.
function videoLabel(info) {
    const parts = [];
    if (info?.width > 0 && info?.height > 0)
        parts.push(`${info.width}×${info.height}`);
    if (info?.fps > 0)
        parts.push(`${Math.round(info.fps)} FPS`);
    return parts.join(" · ");
}
// The line for a copy or move that runs, as a string key and its values; null
// when none runs. index counts from 1 and stops at total.
function transferLine(view) {
    if (!view?.running)
        return null;
    const total = view.total ?? 0;
    return {
        key: `transfer.${view.mode === "move" ? "move" : "copy"}.running`,
        values: { index: Math.min((view.index ?? 0) + 1, total), total, percent: view.percent ?? 0 },
    };
}
// The list shows this many recordings at a time; the player steps through all.
const PAGE_SIZE = 100;
function pageCount(total) {
    return Math.max(1, Math.ceil(total / PAGE_SIZE));
}
// A page that is there: after deletes or a move the last one can be gone.
function clampPage(page, total) {
    return Math.min(Math.max(page, 0), pageCount(total) - 1);
}
// The selection with all of page added, or, when all of it was in, taken out;
// the other pages' selection stays.
function togglePage(selected, page) {
    const next = new Set(selected);
    const all = page.length > 0 && page.every((name) => next.has(name));
    for (const name of page) {
        if (all)
            next.delete(name);
        else
            next.add(name);
    }
    return next;
}
// The selected names in the list's order (newest first), leaving out any no
// longer in it.
function selectedNames(items, selected) {
    return items.map((item) => item.name).filter((name) => selected.has(name));
}
// The selection with name added, or taken out when it was in.
function toggleSelected(selected, name) {
    const next = new Set(selected);
    if (next.has(name))
        next.delete(name);
    else
        next.add(name);
    return next;
}
function durationLabel(seconds) {
    if (!(seconds > 0))
        return "";
    const total = Math.round(seconds);
    const pad = (value) => String(value).padStart(2, "0");
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total / 60) % 60;
    return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}
// At least this many columns; more on wide screens, while cards stay as wide as
// on Deck (183 px there: three in 573).
const ALBUM_COLUMNS = 3;
const ALBUM_CARD_MIN = 180;
const ALBUM_GAP = 12;
// As many columns as fit cards of Deck's size in a row this wide.
function albumColumns(width) {
    return Math.max(ALBUM_COLUMNS, Math.floor((width + ALBUM_GAP) / (ALBUM_CARD_MIN + ALBUM_GAP)));
}
// The video box's height: the scroller's, less the gaps and the rest of the dialog.
function playerBoxMax(scrollerHeight, gap, frame) {
    return Math.floor(scrollerHeight - 2 * gap - frame);
}
// Wide enough for a box that tall at the screen's shape, within the room there is.
function playerDialogWidth(box, screenWidth, screenHeight, sides, room) {
    return Math.floor(Math.min(box * screenWidth / screenHeight + sides, room));
}
// Full screen: a video the size of the screen is drawn one video pixel per screen
// pixel, at a whole-pixel offset, in CSS px. Steam's page rounds its size up
// (854x534 at 1.5 for Deck's 1280x800), and filling it scaled the video by
// 1281/1280, which blurred every pixel; hence the one pixel of slack. null for any
// other size, which is scaled to fill the screen: a smaller one drawn one to one
// left a black border around it on a larger screen.
const SCREEN_ROUNDING = 1;
function pixelExactBox(videoWidth, videoHeight, pageWidth, pageHeight, ratio) {
    if (!(videoWidth > 0 && videoHeight > 0 && ratio > 0))
        return null;
    const width = Math.floor(pageWidth * ratio);
    const height = Math.floor(pageHeight * ratio);
    const fits = (video, screen) => video <= screen && screen - video <= SCREEN_ROUNDING;
    if (!fits(videoWidth, width) || !fits(videoHeight, height))
        return null;
    return {
        left: Math.floor((width - videoWidth) / 2) / ratio,
        top: Math.floor((height - videoHeight) / 2) / ratio,
        width: videoWidth / ratio,
        height: videoHeight / ratio,
    };
}
function readVarint(bytes, at) {
    let value = 0;
    let scale = 1;
    while (at < bytes.length) {
        const byte = bytes[at++];
        value += (byte & 0x7f) * scale;
        scale *= 128;
        if (!(byte & 0x80))
            break;
    }
    return [value, at];
}
// Top-level varint fields of a protobuf message, by field number.
function readVarintFields(data) {
    const bytes = typeof data === "string" ? Uint8Array.from(atob(data), (c) => c.charCodeAt(0))
        : data instanceof Uint8Array ? data : new Uint8Array(data);
    const fields = {};
    let at = 0;
    while (at < bytes.length) {
        let key;
        [key, at] = readVarint(bytes, at);
        const type = key % 8;
        const field = Math.floor(key / 8);
        if (type === 0) {
            let value;
            [value, at] = readVarint(bytes, at);
            fields[field] = value;
        }
        else if (type === 1)
            at += 8;
        else if (type === 5)
            at += 4;
        else if (type === 2) {
            let length;
            [length, at] = readVarint(bytes, at);
            at += length;
        }
        else
            break;
    }
    return fields;
}
// A damaged stretch of a recording (a capture recovered from a pulled-out drive)
// stops the browser's player for good with a decode error. The player loads the
// file again past the spot: 1 s on, then twice as far each time it fails again
// before getting beyond its last skip, as the browser can go back to a broken
// packet seconds before the point asked for. null: give up and show the error.
const SKIP_TRIES = 5;
function skipPast(at, duration, last) {
    const again = !!last && at <= last.target + 1;
    const tries = again ? last.tries + 1 : 1;
    const target = (again ? Math.max(at, last.target) : at) + 2 ** (tries - 1);
    if (tries > SKIP_TRIES || !Number.isFinite(duration) || target >= duration)
        return null;
    return { target, tries };
}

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

function steamLocale() {
    return window.LocalizationManager?.m_rgLocalesToUse?.[0] || navigator.language || "en";
}
// Steam's "Enable HDR" toggle in the display settings; undefined when unreadable.
function steamHdrEnabled() {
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
function focusSettingRow(label) {
    const context = window.FocusNavController?.GetActiveContext?.();
    for (const tree of context?.m_rgGamepadNavigationTrees || []) {
        const root = tree?.m_Root;
        const page = root?.m_element?.ownerDocument;
        const text = page && [...page.querySelectorAll("div")]
            .find((element) => element.childElementCount === 0 && element.textContent.trim() === label);
        if (!text)
            continue;
        // The deepest node holding the label is the setting's row.
        let found = null;
        const walk = (node, depth) => {
            if (!node || depth > 80)
                return;
            if (node.m_element?.contains(text))
                found = node;
            (node.m_rgChildren || []).forEach((child) => walk(child, depth + 1));
        };
        walk(root, 0);
        if (found?.BTakeFocus?.())
            return true;
    }
    return false;
}
function openHdrSettings() {
    DFL.Navigation?.CloseSideMenus?.();
    DFL.Navigation?.Navigate?.(DISPLAY_SETTINGS_ROUTE);
    const label = window.LocalizationManager?.LocalizeString?.("#Settings_HDR_Enable");
    if (!label || label === "#Settings_HDR_Enable")
        return;
    const started = Date.now();
    const attempt = () => {
        let done = false;
        try {
            done = focusSettingRow(label);
        }
        catch (error) {
            console.warn("Screen Recorder: could not focus the HDR setting", error);
            return;
        }
        if (!done && Date.now() - started < HDR_FOCUS_WAIT_MS)
            setTimeout(attempt, 100);
    };
    setTimeout(attempt, 100);
}
// Give focus the way the controller would, through the navigation node Steam keeps
// for the element: a browser focus moves the highlight, but not where the next
// press of up or down starts from.
function takeSteamFocus(element) {
    const target = element?.querySelector?.("button, [tabindex]") ?? element;
    if (!target)
        return;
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
function fitFilePicker(promise) {
    const page = DFL.findSP?.()?.window?.document;
    if (!page)
        return promise;
    const started = Date.now();
    const timer = setInterval(() => {
        const picker = page.querySelector(".deckyFilePicker");
        const list = picker && [...picker.querySelectorAll(".Panel")]
            .find((element) => page.defaultView.getComputedStyle(element).overflowY === "scroll");
        if (!list) {
            if (Date.now() - started > PICKER_WAIT_MS)
                clearInterval(timer);
            return;
        }
        clearInterval(timer);
        let scroller = picker;
        while (scroller && page.defaultView.getComputedStyle(scroller).overflowY !== "auto")
            scroller = scroller.parentElement;
        if (!scroller)
            return;
        scroller.style.paddingTop = "0px";
        scroller.style.paddingBottom = "0px";
        const over = scroller.scrollHeight - scroller.clientHeight;
        if (over <= 0)
            return;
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
function narrowDialog(inner, width) {
    let dialog = inner;
    while (dialog && !dialog.classList?.contains("DialogContent"))
        dialog = dialog.parentElement;
    if (!dialog)
        return undefined;
    const saved = dialog.style.width;
    dialog.style.width = `${width}px`;
    return () => { dialog.style.width = saved; };
}
function fitPlayerDialog(inner, frameOf) {
    let scroller = inner;
    while (scroller && scroller.ownerDocument.defaultView.getComputedStyle(scroller).overflowY !== "auto") {
        scroller = scroller.parentElement;
    }
    if (!scroller)
        return null;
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
        if (frameOf)
            playerFrame = frame;
        // The scroller spans the space between Steam's bars. A fixed share of
        // the screen let the dialog run 13 px under the bottom bar at 1500x844.
        box = playerBoxMax(scroller.clientHeight, PLAYER_GAP, frame);
        const view = scroller.ownerDocument.defaultView;
        const style = view.getComputedStyle(scroller);
        const room = scroller.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const now = dialog.offsetWidth;
        const sides = now - inner.offsetWidth;
        const width = playerDialogWidth(box, view.innerWidth, view.innerHeight, sides, room);
        if (width > now)
            dialog.style.width = `${width}px`;
    }
    return {
        box,
        restore: () => {
            [scroller.style.paddingTop, scroller.style.paddingBottom] = saved;
            if (savedWidth !== null)
                dialog.style.width = savedWidth;
        },
    };
}
// Steam's system settings arrive as a serialized CMsgSystemManagerSettings.
// Field 38 is display_colorgamut_labelset: which end of the color vibrancy
// slider is Native. The backend reads that from the display's EDID first and
// uses this only without one. Settings updates may carry only the changed fields.
const LABELSET_FIELD = 38;
let settingsRegistration = null;
let sentLabelset = null;
function unwatchDisplaySettings() {
    settingsRegistration?.unregister?.();
    settingsRegistration = null;
}
function watchDisplaySettings() {
    try {
        settingsRegistration = SteamClient.System.RegisterForSettingsChanges((data) => {
            try {
                const labelset = readVarintFields(data)[LABELSET_FIELD];
                if (labelset === undefined || labelset === sentLabelset)
                    return;
                sentLabelset = labelset;
                setColorLabelset(labelset).catch(() => { });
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

// Layer 1: the plugin's text, by language.
const STRINGS = {
    en: {
        "status.loading": "Loading…",
        "status.idle": "Ready",
        "status.starting": "Starting…",
        "status.recording.short": "Recording",
        "status.saving": "Saving…",
        "action.start": "Start Recording",
        "close_on_start": "Close Menu on Start",
        "action.stop": "Stop and Save",
        "section.settings": "Settings",
        "section.saved": "Saved",
        "method": "Capture Method",
        "method.kms": "KMS",
        "method.pw": "PipeWire",
        "method.kms.note": "Everything on screen, including the mouse cursor and overlays\nDisplay color settings are applied to the recording",
        "method.pw.note": "Game, Steam UI, Quick Access menu and notifications",
        "original.label": "Record Original Colors",
        "original.note.oled": "While recording, turns off mura correction, sets color vibrancy to Native, uses the native color temperature and turns off night mode. The screen looks more vivid and panel unevenness may show",
        "original.note.oled.plain": "While recording, turns off mura correction, sets color vibrancy to Native, uses the native color temperature and turns off night mode. Panel unevenness may show meanwhile",
        "original.note.pale": "While recording, sets color vibrancy to Native, uses the native color temperature and turns off night mode. The screen looks paler meanwhile",
        "original.note.vivid": "While recording, sets color vibrancy to Native, uses the native color temperature and turns off night mode. The screen looks more vivid meanwhile",
        "original.note.plain": "While recording, sets color vibrancy to Native, uses the native color temperature and turns off night mode",
        "original.note.pale.srgb": "While recording, sets color vibrancy to sRGB, uses the native color temperature and turns off night mode. The screen looks paler meanwhile",
        "original.note.plain.srgb": "While recording, sets color vibrancy to sRGB, uses the native color temperature and turns off night mode",
        "original.note.hdr": "While recording, keeps SDR colors as they are in the HDR output (color vibrancy 0), uses the native color temperature and turns off night mode. The screen looks paler meanwhile",
        "original.note.hdr.plain": "While recording, keeps SDR colors as they are in the HDR output (color vibrancy 0), uses the native color temperature and turns off night mode",
        "original.warn.hdr_narrow": "On this monitor, SDR content (non-HDR games, Steam UI) records in different colors while HDR is on. Turn off HDR to record original colors",
        "original.warn.hdr_narrow.game": "This HDR game records in its original colors. Only SDR layers over it, such as the Steam overlay and notifications, record in different colors on this monitor",
        "original.warn.open": "Open HDR Settings",
        "hdr.plain": "uncalibrated",
        "hdr.external": "HDR10 display",
        "hdr.external_sdr": "HDR10 display",
        "quality": "Quality",
        "preset_low": "Low",
        "preset_medium": "Medium",
        "preset_default": "High",
        "preset_ultra": "Ultra",
        "bitrate": "{rate} Mbps at 800p · {rate1080} Mbps at 1080p",
        "preset_custom": "Custom",
        "bitrate.custom": "Bit Rate",
        "bitrate.custom.note": "{rate} Mbps at every resolution",
        "mic": "Record Microphone",
        "mic.mono": "Record in Mono",
        "mic.mono.note": "Combines the microphone channels into one, heard equally on both sides",
        "mic.separate": "Save as Separate Track",
        "mic.note.mix": "Mixed into the game audio as one track",
        "mic.note.separate": "Saved as a second audio track",
        "active": "{width}x{height} · {rate} Mbps",
        "fps": "Frame Rate",
        "fps.note": "30 FPS lowers the load while recording. The bit rate stays the same",
        "hdr.peak": "HDR Peak Brightness",
        "hdr.note": "For HDR games recorded with KMS. Set it to the game's own HDR peak brightness. Anything brighter than white is eased off instead of clipped",
        "hdr.white": "Keep HDR Highlights",
        "hdr.white.203.note": "Most scenes record about as bright as the game shows them (paper white 203)",
        "hdr.white.300.note": "Everything records a little darker, and bright parts like sunlight and reflections lose less detail (paper white 300)",
        "hdr.rgb10.failed": "10-bit HDR capture did not start on this device, so HDR games record in 8-bit. Debanding smooths skies and dark gradients, but some banding may remain",
        "hdr.rgb10.retry": "Retry 10-bit",
        "hdr.rgb10.retry.note": "The next HDR recording tries 10-bit again, and falls back to 8-bit if it still fails",
        "free": "{gb} GB free",
        "last": "Last recording",
        "folder.change": "Change Save Folder",
        "folder.default": "Use Default Folder",
        "folder.fat32": "FAT32: recordings over 4 GB cannot be saved here",
        "recordings": "Recordings",
        "recordings.empty": "No recordings in the save folder yet",
        "recovering": "Recovering…",
        "recovering.waiting": "Waiting to recover",
        "recovering.failed": "Could not recover",
        "recovering.delete.title": "Delete this recording?",
        "recovering.delete.body": "It could not be recovered. What was recorded is deleted.",
        "player.hint": "A Play/Pause · ◀ ▶ 5 Seconds · L1/R1 Previous/Next · Y Full Screen · B Back",
        "player.fullscreen": "Full Screen",
        "player.error": "Could not play this recording",
        "player.skipped": "Skipped a damaged part of this recording",
        "delete": "Delete",
        "delete.title": "Delete this recording?",
        "delete.body": "{name} will be deleted from the device. This cannot be undone.",
        "delete.many.title": "Delete {count} recordings?",
        "delete.many.body": "They will be deleted from the device. This cannot be undone.",
        "copy": "Copy",
        "move": "Move",
        "select": "Select",
        "select.count": "{count} selected",
        "select.all": "Select All",
        "page.prev": "Previous Page",
        "page.next": "Next Page",
        "page.hint": "L1/R1 Previous/Next Page · {page} / {pages}",
        "page.count": "{page} / {pages}",
        "play": "Play",
        "options": "Options",
        "ok": "OK",
        "drive.title": "Choose a Drive",
        "drive.internal": "Internal Drive",
        "drive.sd": "microSD Card",
        "drive.usb": "USB Drive",
        "drive.none": "No microSD card or USB drive is connected",
        "drive.unmounted": "Not mounted · {fstype}",
        "drive.mounting": "Mounting…",
        "drive.mount_failed": "Could not mount this drive",
        "transfer.copy.title": "Copying",
        "transfer.move.title": "Moving",
        "transfer.copy.done": "Copy Complete",
        "transfer.move.done": "Move Complete",
        "transfer.copy.cancelled": "Copy Cancelled",
        "transfer.move.cancelled": "Move Cancelled",
        "transfer.failed": "Copy or Move Problem",
        "transfer.count": "{done} of {total} done",
        "transfer.failed.count": "{failed} of {total} could not be copied or moved",
        "transfer.folder": "To {folder}",
        "transfer.hide": "Close",
        "transfer.copy.running": "Copying {index}/{total} · {percent}%",
        "transfer.move.running": "Moving {index}/{total} · {percent}%",
        "transfer.cancel": "Cancel",
        "err.transfer_invalid": "Those recordings are no longer there",
        "err.transfer_busy": "Another copy or move is still running",
        "err.transfer_same_folder": "Choose a folder other than the save folder",
        "err.transfer_not_writable": "Can't write to that folder",
        "err.transfer_no_space": "Not enough free space in that folder",
        "err.transfer_too_large": "Recordings over 4 GB cannot be copied or moved to a FAT32 drive",
        "err.output_invalid": "Can't save to that folder",
        "section.tools": "Tools",
        "compare": "Compare PipeWire and KMS",
        "compare.note": "Records the same screen with PipeWire, then with KMS, 5 seconds each. Closes this menu first",
        "compare.step": "Comparison {index}/{steps} · {method}",
        "pattern": "Show Color Test Pattern",
        "pattern.note": "Full screen over the Steam UI. Tap the screen or wait 60 seconds to close it. Not visible while a game is running",
        "err.start_failed": "Could not start recording",
        "err.kms_no_frames": "KMS capture got no picture from this display. Try PipeWire.",
        "err.capture_stopped": "Recording stopped unexpectedly. The part captured so far was saved.",
        "err.save_failed": "Could not save the recording",
        "err.output_missing": "The save folder's drive was not found. Check that it is connected",
        "err.drive_removed": "The save folder's drive was disconnected, so recording stopped. Connect it again to save what was recorded",
        "err.remount_failed": "The save folder's drive was not found. Connect it and try again",
        "err.audio_stopped": "Game audio recording stopped. The video continues without it.",
        "err.mic_stopped": "Microphone recording stopped. The video continues without it.",
        "err.mic_missing": "No microphone was found. Recording without it.",
        "dismiss": "Dismiss",
        "remount": "Mount Again",
        "toast.saved": "Recording saved",
        "toast.failed": "Recording problem",
        "toast.compared": "Comparison saved",
        "toast.compared.body": "{count} recordings saved",
    },
    ko: {
        "status.loading": "불러오는 중…",
        "status.idle": "대기 중",
        "status.starting": "시작하는 중…",
        "status.recording.short": "녹화 중",
        "status.saving": "저장하는 중…",
        "action.start": "녹화 시작",
        "close_on_start": "녹화 시작 시 메뉴 닫기",
        "action.stop": "중지하고 저장",
        "section.settings": "설정",
        "section.saved": "저장 위치",
        "method": "캡처 방식",
        "method.kms": "KMS",
        "method.pw": "PipeWire",
        "method.kms.note": "마우스 커서와 오버레이 포함 화면 전체 녹화\n디스플레이 색상 설정이 녹화에 반영됩니다",
        "method.pw.note": "게임, Steam UI, 빠른 메뉴, 알림 녹화",
        "original.label": "원본 색으로 녹화",
        "original.note.oled": "녹화 중에만 무라 보정을 끄고 채도를 Native로, 색온도를 기본으로 바꾸며 야간 모드를 끕니다. 그동안 화면 색이 진해지고 패널 얼룩이 보일 수 있습니다",
        "original.note.oled.plain": "녹화 중에만 무라 보정을 끄고 채도를 Native로, 색온도를 기본으로 바꾸며 야간 모드를 끕니다. 그동안 패널 얼룩이 보일 수 있습니다",
        "original.note.pale": "녹화 중에만 채도를 Native로, 색온도를 기본으로 바꾸며 야간 모드를 끕니다. 그동안 화면 색이 흐려 보입니다",
        "original.note.vivid": "녹화 중에만 채도를 Native로, 색온도를 기본으로 바꾸며 야간 모드를 끕니다. 그동안 화면 색이 진해 보입니다",
        "original.note.plain": "녹화 중에만 채도를 Native로, 색온도를 기본으로 바꾸며 야간 모드를 끕니다",
        "original.note.pale.srgb": "녹화 중에만 채도를 sRGB로, 색온도를 기본으로 바꾸며 야간 모드를 끕니다. 그동안 화면 색이 흐려 보입니다",
        "original.note.plain.srgb": "녹화 중에만 채도를 sRGB로, 색온도를 기본으로 바꾸며 야간 모드를 끕니다",
        "original.note.hdr": "녹화 중에만 HDR 출력의 SDR 색을 원래 색 그대로(채도 0) 맞추고, 색온도를 기본으로 바꾸며 야간 모드를 끕니다. 그동안 화면 색이 흐려 보입니다",
        "original.note.hdr.plain": "녹화 중에만 HDR 출력의 SDR 색을 원래 색 그대로(채도 0) 맞추고, 색온도를 기본으로 바꾸며 야간 모드를 끕니다",
        "original.warn.hdr_narrow": "이 모니터는 HDR을 켜면 SDR 화면(HDR이 아닌 게임, Steam UI)이 원본과 다른 색으로 녹화됩니다. 원본 색으로 녹화하려면 HDR을 끄세요",
        "original.warn.hdr_narrow.game": "HDR 게임 화면은 원본 색으로 녹화됩니다. 이 모니터에서는 그 위의 Steam 오버레이와 알림 같은 SDR 화면만 다른 색으로 녹화됩니다",
        "original.warn.open": "HDR 설정 열기",
        "hdr.plain": "보정 없음",
        "hdr.external": "HDR10 화면",
        "hdr.external_sdr": "HDR10 화면",
        "quality": "화질",
        "preset_low": "낮음",
        "preset_medium": "중간",
        "preset_default": "높음",
        "preset_ultra": "가장 높음",
        "bitrate": "800p {rate} Mbps · 1080p {rate1080} Mbps",
        "preset_custom": "직접 설정",
        "bitrate.custom": "비트레이트",
        "bitrate.custom.note": "모든 해상도에서 {rate} Mbps",
        "mic": "마이크 녹음",
        "mic.mono": "모노로 녹음",
        "mic.mono.note": "마이크 채널을 하나로 합쳐 양쪽에서 똑같이 들리게 합니다",
        "mic.separate": "별도 트랙으로 저장",
        "mic.note.mix": "게임 소리와 섞어 한 트랙으로 저장합니다",
        "mic.note.separate": "두 번째 오디오 트랙으로 저장합니다",
        "active": "{width}x{height} · {rate} Mbps",
        "fps": "프레임 레이트",
        "fps.note": "30 FPS는 녹화 부담이 줄어듭니다. 비트레이트는 같습니다",
        "hdr.peak": "HDR 최대 밝기",
        "hdr.note": "KMS로 HDR 게임을 녹화할 때 쓰입니다. 게임의 HDR 최대 밝기 설정과 같게 맞추세요. 흰색보다 밝은 부분은 잘리지 않고 부드럽게 줄어듭니다",
        "hdr.white": "HDR 하이라이트 보존",
        "hdr.white.203.note": "대부분의 장면이 게임 화면과 비슷한 밝기로 녹화됩니다 (페이퍼화이트 203)",
        "hdr.white.300.note": "전체가 조금 어두워지는 대신 햇빛이나 반사광 같은 밝은 부분이 덜 뭉개집니다 (페이퍼화이트 300)",
        "hdr.rgb10.failed": "이 기기에서 10비트 HDR 녹화를 시작하지 못해 HDR 게임을 8비트로 녹화합니다. 하늘이나 어두운 그라데이션의 계단 무늬는 디밴딩으로 줄이지만 조금 남을 수 있습니다",
        "hdr.rgb10.retry": "10비트 다시 시도",
        "hdr.rgb10.retry.note": "다음 HDR 녹화에서 10비트를 다시 시도하고, 또 실패하면 8비트로 녹화합니다",
        "free": "남은 공간 {gb}GB",
        "last": "최근 녹화",
        "folder.change": "저장 위치 변경",
        "folder.default": "기본 위치로 되돌리기",
        "folder.fat32": "FAT32: 4GB가 넘는 녹화는 저장되지 않습니다",
        "recordings": "녹화 목록",
        "recordings.empty": "저장 위치에 녹화가 아직 없습니다",
        "recovering": "복구 중…",
        "recovering.waiting": "복구 대기",
        "recovering.failed": "복구 실패",
        "recovering.delete.title": "이 녹화를 삭제할까요?",
        "recovering.delete.body": "복구하지 못한 녹화입니다. 녹화된 내용이 삭제됩니다.",
        "player.hint": "A 재생/일시정지 · ◀ ▶ 5초 이동 · L1/R1 이전/다음 · Y 전체 화면 · B 뒤로",
        "player.fullscreen": "전체 화면",
        "player.error": "이 녹화를 재생하지 못했습니다",
        "player.skipped": "이 녹화의 손상된 부분을 건너뛰었습니다",
        "delete": "삭제",
        "delete.title": "이 녹화를 삭제할까요?",
        "delete.body": "{name}을(를) 기기에서 삭제합니다. 되돌릴 수 없습니다.",
        "delete.many.title": "녹화 {count}개를 삭제할까요?",
        "delete.many.body": "기기에서 삭제합니다. 되돌릴 수 없습니다.",
        "copy": "복사",
        "move": "이동",
        "select": "선택",
        "select.count": "{count}개 선택",
        "select.all": "모두 선택",
        "page.prev": "이전 페이지",
        "page.next": "다음 페이지",
        "page.hint": "L1/R1 이전/다음 페이지 · {page} / {pages}",
        "page.count": "{page} / {pages}",
        "play": "재생",
        "options": "옵션",
        "ok": "확인",
        "drive.title": "드라이브 선택",
        "drive.internal": "내장 드라이브",
        "drive.sd": "microSD 카드",
        "drive.usb": "USB 드라이브",
        "drive.none": "연결된 microSD 카드나 USB 드라이브가 없습니다",
        "drive.unmounted": "마운트 안 됨 · {fstype}",
        "drive.mounting": "마운트하는 중…",
        "drive.mount_failed": "이 드라이브를 마운트하지 못했습니다",
        "transfer.copy.title": "복사 중",
        "transfer.move.title": "이동 중",
        "transfer.copy.done": "복사 완료",
        "transfer.move.done": "이동 완료",
        "transfer.copy.cancelled": "복사 취소됨",
        "transfer.move.cancelled": "이동 취소됨",
        "transfer.failed": "복사·이동 문제 발생",
        "transfer.count": "{total}개 중 {done}개 완료",
        "transfer.failed.count": "{total}개 중 {failed}개를 복사하거나 이동하지 못했습니다",
        "transfer.folder": "대상: {folder}",
        "transfer.hide": "닫기",
        "transfer.copy.running": "복사 중 {index}/{total} · {percent}%",
        "transfer.move.running": "이동 중 {index}/{total} · {percent}%",
        "transfer.cancel": "취소",
        "err.transfer_invalid": "그 녹화가 더 이상 없습니다",
        "err.transfer_busy": "다른 복사나 이동이 아직 진행 중입니다",
        "err.transfer_same_folder": "저장 위치가 아닌 다른 폴더를 고르세요",
        "err.transfer_not_writable": "그 폴더에는 쓸 수 없습니다",
        "err.transfer_no_space": "그 폴더에 남은 공간이 부족합니다",
        "err.transfer_too_large": "FAT32 드라이브에는 4GB가 넘는 녹화를 복사하거나 이동할 수 없습니다",
        "err.output_invalid": "그 폴더에는 저장할 수 없습니다",
        "section.tools": "도구",
        "compare": "PipeWire·KMS 비교 녹화",
        "compare.note": "같은 화면을 PipeWire, KMS 순서로 5초씩 녹화합니다. 먼저 이 메뉴를 닫습니다",
        "compare.step": "비교 녹화 {index}/{steps} · {method}",
        "pattern": "색상 테스트 패턴 표시",
        "pattern.note": "Steam 화면 위에 전체 화면으로 표시합니다. 화면을 탭하거나 60초가 지나면 닫힙니다. 게임 실행 중에는 보이지 않습니다",
        "err.start_failed": "녹화를 시작하지 못했습니다",
        "err.kms_no_frames": "KMS 캡처가 이 화면의 영상을 받지 못했습니다. PipeWire로 녹화해 보세요.",
        "err.capture_stopped": "녹화가 예기치 않게 중단되었습니다. 그때까지 녹화된 부분은 저장했습니다.",
        "err.save_failed": "녹화를 저장하지 못했습니다",
        "err.output_missing": "저장 위치 드라이브를 찾을 수 없습니다. 연결되어 있는지 확인하세요",
        "err.drive_removed": "저장 위치 드라이브 연결이 끊겨 녹화가 중단되었습니다. 다시 연결하면 그때까지 녹화된 부분을 저장합니다",
        "err.remount_failed": "저장 위치 드라이브를 찾지 못했습니다. 드라이브를 연결한 뒤 다시 시도하세요",
        "err.audio_stopped": "게임 소리 녹음이 중단되었습니다. 영상은 계속 녹화합니다.",
        "err.mic_stopped": "마이크 녹음이 중단되었습니다. 영상은 계속 녹화합니다.",
        "err.mic_missing": "마이크를 찾지 못했습니다. 마이크 없이 녹화합니다.",
        "dismiss": "닫기",
        "remount": "다시 마운트",
        "toast.saved": "녹화 저장 완료",
        "toast.failed": "녹화 문제 발생",
        "toast.compared": "비교 녹화 저장 완료",
        "toast.compared.body": "녹화 {count}개 저장",
    },
};

// Layer 4: what the parts of the UI draw with.

// Loosely typed: Steam's components take props their types do not list.
const h = SP_REACT.createElement;
const RECORDING_COLOR = "#ff6b6b";
const IDLE_COLOR = "#9aa4ae";
const ERROR_COLOR = "#ff7a7a";
const WARN_COLOR = "#ffc83d";
const NOTE = { fontSize: "12px", lineHeight: "16px", color: "#b8bcbf", whiteSpace: "pre-line" };
const FILE_NAME = { fontSize: "12px", lineHeight: "16px", color: "#d6dade", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" };
const CARD = {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    minHeight: "48px",
    padding: "10px 14px",
    borderRadius: "8px",
    boxSizing: "border-box",
};
// Decky's file picker, choosing a folder.
const FOLDER_PICKER = 1;
const DOT = { width: "10px", height: "10px", borderRadius: "50%", flexShrink: 0 };
const LANG = pickLang(steamLocale());
function t(key, values) {
    return translate(STRINGS, LANG, key, values);
}
// The Quick Access title class casts a dark 12 px shadow (for the panel header);
// in a modal it darkened whatever sat under the title.
const MODAL_TITLE = { marginBottom: "12px", boxShadow: "none" };

// Layer 5: where focus and scrolling go in the panel as it is rebuilt, and the
// echoed button presses it drops. The Steam behaviour this leans on is listed in
// steam-internals.ts.

// Steam scrolls a newly focused row into view smoothly on its own. The top group
// (status card, record button) scrolls to the very top instead, smoothly, so the
// card is never cut off. Steam's own scroll must stay out of that group: it can
// cancel a smooth scroll and jump at once when the target is far away (measured
// 2026-11-19: 251 -> 805 in one step). "force" with a handler makes Steam call
// only this handler there. No second call after 150 ms (Hangul IME Bridge 1.2.5
// needs one without "force"): here it restarted the smooth scroll near the end
// and dragged out the last 30 px for another 200 ms.
const SCROLL_EDGE_ATTR = "data-screen-recorder-scroll";
// Pinned top while recording, over the Quick Access panel's own background.
// Decky's title bar is transparent and lies over the first ~50 px of the
// scroller, so the pinned block reaches up to the scroller's top edge (padding
// as tall as its resting offset, the same amount of negative margin) and covers
// what scrolls behind the title too.
function pinnedTopStyle(offset) {
    return {
        position: "sticky",
        top: 0,
        zIndex: 3,
        paddingTop: `${offset}px`,
        marginTop: `${-offset}px`,
        background: "rgb(14, 20, 27)",
        boxShadow: "0 6px 8px -6px rgba(0, 0, 0, 0.6)",
    };
}
// The element that scrolls the Quick Access panel.
function findScroller(element) {
    const view = element?.ownerDocument?.defaultView;
    for (let node = element?.parentElement; node && view; node = node.parentElement) {
        const overflow = view.getComputedStyle(node).overflowY;
        if ((overflow === "auto" || overflow === "scroll") && node.scrollHeight > node.clientHeight)
            return node;
    }
    return null;
}
// A plain div carries the marker: Steam rewrites the class of its focusable
// nodes when focus moves, but leaves this div alone.
let topGroupElement = null;
// Decky's plugin list and a plugin's page share the Quick Access tab's scroller,
// so the page opened as far down as the list had been scrolled to reach it
// (measured 2026-11-19: 78 px, the status card half hidden).
let panelTop = null;
// Once, at 0 ms, was enough (also in Hangul IME Bridge, user confirmed).
function resetPanelScroll() {
    const timer = setTimeout(() => {
        // Leave it if Steam has put focus on a row below the status card.
        const focused = panelTop?.parentElement?.querySelector(".gpfocus");
        if (focused && !focused.closest(`[${SCROLL_EDGE_ATTR}="top"]`))
            return;
        const scroller = findScroller(panelTop);
        if (scroller)
            scroller.scrollTop = 0;
    }, 0);
    return () => clearTimeout(timer);
}
// B closing a dropdown or a modal reaches the panel once more as it shows again
// (32 and 43 ms after it, measured 2026-11-19), and Decky took it as Back to the
// plugin list. It is dropped as Steam's vgp_oncancel DOM event on the panel's
// div, not with a Focusable around the panel: an extra nav node there changes
// where Steam puts focus back after a modal (AdGuard VPN 0.8.2).
const echoGuarded = new WeakSet();
function dropEchoedBack(event) {
    if (Date.now() - panelShownAt >= MENU_ECHO_MS)
        return;
    // What a Focusable's onCancelButton does when it handles the button.
    event.stopPropagation();
    event.preventDefault();
}
function panelRef(element) {
    panelTop = element;
    if (element && !echoGuarded.has(element)) {
        echoGuarded.add(element);
        element.addEventListener("vgp_oncancel", dropEchoedBack);
    }
}
function ScrollPanel(...children) {
    return h("div", { ref: panelRef }, ...children);
}
// The status card and the record button: focus here shows the top of the panel.
function TopGroup(...children) {
    return h("div", {
        [SCROLL_EDGE_ATTR]: "top",
        ref: (element) => { topGroupElement = element; },
    }, h(DFL.Focusable, {
        "flow-children": "column",
        scrollIntoViewWhenChildFocused: "force",
        fnScrollIntoViewHandler: () => {
            findScroller(topGroupElement)?.scrollTo({ top: 0, behavior: "smooth" });
            return true;
        },
    }, ...children));
}
// The saved info and its buttons, with no Focusable around them: as a group,
// Steam put focus back on its first row after the recordings modal instead of
// the button that opened it (measured 2026-11-20).
function ScrollGroup(...children) {
    return h(SP_REACT.Fragment, null, ...children);
}
// A dropdown's menu or a modal hides the Quick Access menu, and the panel is taken
// down and built anew; Steam then focuses something else. The control that opened
// it takes focus back once the page shows.
let menuOpenId = null;
let menuOpenedAt = 0;
// Where the panel was scrolled when that menu or modal opened. The rebuilt panel
// starts at the top; it goes back here before it is first drawn, so it does not
// show the top and then jump.
let menuScrollTop = null;
function forgetMenu() {
    menuOpenId = null;
    menuOpenedAt = 0;
    menuScrollTop = null;
}
// The return from a long modal counts from now.
function restartMenuReturn() {
    menuOpenedAt = Date.now();
}
function notePanelShown() {
    panelShownAt = Date.now();
}
function markMenuOpen(id) {
    menuOpenId = id;
    menuOpenedAt = Date.now();
    menuScrollTop = findScroller(slotElements[id])?.scrollTop ?? null;
}
const MENU_RETURN_MS = 60000;
// Steam itself puts focus back on the opener as the page shows (2 ms after it,
// measured 2026-11-20, once no Focusable wrapped the panel or the saved group);
// this one try is a fallback and changes nothing then.
const FOCUS_SETTLE_MS = 20;
// The press that closes a dropdown's menu reaches the panel once more as it shows
// again; on the dropdown it would open the menu again. No hand presses that soon.
let menuReturnedAt = 0;
const MENU_ECHO_MS = 150;
// The same echo can land on whatever Steam focuses first when the panel shows or
// is built anew, which is the record button; in a game it came later than
// MENU_ECHO_MS and started a recording. The record button ignores presses this
// soon after the panel shows, mounts or gets a dropdown's focus back.
let panelShownAt = 0;
const RECORD_GUARD_MS = 150;
const slotElements = {};
// The A that opens a dropdown or a modal can reach it once more as it appears and
// press what it focused first (closing the menu on its current choice, pausing the
// player). As in AdGuard VPN 0.8.2: an A within 150 ms of the menu or modal
// appearing is dropped, caught first in the page it is drawn in. B and touch are
// left alone; the B that closes one is handled on the panel's side.
let modalShownAt = 0;
const OPEN_ECHO_MS = 150;
const OPEN_GUARD_MS = 1500;
function markModalShown() {
    modalShownAt = Date.now();
}
function guardOpenEcho() {
    let page;
    try {
        page = DFL.findSP?.()?.document;
    }
    catch {
        page = null;
    }
    if (!page)
        return;
    modalShownAt = Date.now();
    const dropEcho = (event) => {
        if (Date.now() - modalShownAt >= OPEN_ECHO_MS)
            return;
        event.stopPropagation();
        event.preventDefault();
    };
    page.addEventListener("vgp_onok", dropEcho, true);
    // Long enough for the menu or modal to appear; the check above does the timing.
    setTimeout(() => page.removeEventListener("vgp_onok", dropEcho, true), OPEN_GUARD_MS);
}
// Steam's ConfirmModal; this notes when it appears and passes everything on.
function GuardedConfirmModal(props) {
    SP_REACT.useEffect(markModalShown, []);
    return h(DFL.ConfirmModal, props);
}
// The rebuilt panel starts at the top. Steam scrolls to a row only when focus
// moves to it; when Steam has already put focus back on this row by position,
// TakeFocus changes nothing and the row stayed out of sight (measured
// 2026-11-19: scrollTop 0 after TakeFocus on the focused row, 546 when focus
// came from the record button).
function showInPanel(element) {
    const scroller = findScroller(element);
    if (!element || !scroller)
        return;
    const box = element.getBoundingClientRect();
    const view = scroller.getBoundingClientRect();
    if (box.top >= view.top && box.bottom <= view.bottom)
        return;
    element.scrollIntoView({ block: "center", behavior: "auto" });
}
// Once the page shows, Steam picks where focus goes; this comes just after it.
function focusOnceShown(element) {
    const page = element?.ownerDocument;
    if (!page)
        return undefined;
    let timer = null;
    const focusSoon = () => {
        menuReturnedAt = Date.now();
        panelShownAt = Date.now();
        timer = setTimeout(() => {
            takeSteamFocus(element);
            showInPanel(element);
        }, FOCUS_SETTLE_MS);
    };
    const onShown = () => {
        if (page.visibilityState !== "visible")
            return;
        page.removeEventListener("visibilitychange", onShown);
        focusSoon();
    };
    if (page.visibilityState === "visible")
        focusSoon();
    else
        page.addEventListener("visibilitychange", onShown);
    return () => {
        page.removeEventListener("visibilitychange", onShown);
        clearTimeout(timer);
    };
}
// Wraps a control so it can get focus back. For a dropdown, a press is taken as
// opening its menu, and the echoed press after the menu closes is dropped.
function Slot({ id, menu, children }) {
    const onClickCapture = menu ? (event) => {
        if (Date.now() - menuReturnedAt < MENU_ECHO_MS) {
            event.stopPropagation();
            event.preventDefault();
            return;
        }
        markMenuOpen(id);
        guardOpenEcho();
    } : undefined;
    return h("div", { ref: (element) => { slotElements[id] = element; }, onClickCapture }, children);
}

// Layer 6: the player, the delete confirmation, and copying or moving recordings.
// Recording list and player. The backend serves the files on 127.0.0.1 (Steam's
// pages cannot open local files); Steam's browser engine plays the H.264/AAC MP4s.
const SEEK_SECONDS = 5;
// HTMLMediaElement's MediaError.MEDIA_ERR_DECODE.
const MEDIA_ERR_DECODE = 3;
// Asks first; resolves with the remaining items once the file is gone.
function confirmDelete(item, onDeleted) {
    guardOpenEcho();
    DFL.showModal(h(GuardedConfirmModal, {
        strTitle: t("delete.title"),
        strDescription: t("delete.body", { name: item.name }),
        strOKButtonText: t("delete"),
        onOK: () => deleteRecording(item.name).then((result) => onDeleted(result?.items)).catch(() => { }),
    }));
}
const FSTYPE_NAMES = { exfat: "exFAT", vfat: "FAT32", ntfs: "NTFS", ntfs3: "NTFS" };
const gb = (bytes) => (bytes / 1024 ** 3).toFixed(1);
// The drives to pick a folder on: the internal one, then each microSD card or
// USB drive, whose top is hard to find by browsing from the home folder. Game
// mode mounts only ext4 ones; the others (exFAT and the like) are mounted here
// when picked.
function DriveModal({ drives, onPick, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const [mounting, setMounting] = SP_REACT.useState("");
    const [notice, setNotice] = SP_REACT.useState("");
    const choose = (start) => {
        onPick(start);
        closeModal?.();
    };
    const mount = (drive) => {
        if (mounting)
            return;
        setMounting(drive.device);
        setNotice("");
        mountDrive(drive.device).then((result) => {
            if (result?.path)
                choose(result.path);
            else
                setNotice(t("drive.mount_failed"));
        }).catch(() => setNotice(t("drive.mount_failed"))).finally(() => setMounting(""));
    };
    const button = (label, side, onClick) => h(DFL.DialogButton, {
        style: { display: "flex", justifyContent: "space-between", gap: "12px", marginBottom: "8px" },
        disabled: !!mounting,
        onClick,
    }, h("span", null, label), side ? h("span", { style: { color: "#8b929a" } }, side) : null);
    const free = (bytes) => (bytes !== null && bytes !== undefined ? t("free", { gb: gb(bytes) }) : "");
    const unmounted = drives.unmounted ?? [];
    return h(DFL.ModalRoot, { closeModal }, h("div", { className: DFL.staticClasses.Title, style: MODAL_TITLE }, t("drive.title")), h(DFL.Focusable, { "flow-children": "column" }, button(t("drive.internal"), free(drives.internal?.free), () => choose(drives.internal?.start)), ...(drives.drives ?? []).map((drive) => button(`${t(`drive.${drive.kind}`)} · ${drive.name}`, free(drive.free), () => choose(drive.start))), ...unmounted.map((drive) => button(`${t(`drive.${drive.kind}`)} · ${drive.name}`, mounting === drive.device ? t("drive.mounting") : t("drive.unmounted", { fstype: FSTYPE_NAMES[drive.fstype] ?? String(drive.fstype).toUpperCase() }), () => mount(drive)))), notice ? h("div", { style: { ...NOTE, color: ERROR_COLOR } }, notice)
        : drives.drives?.length || unmounted.length ? null : h("div", { style: NOTE }, t("drive.none")));
}
// Asks for the drive, then opens Decky's folder picker on it: on the last folder
// when that is on the drive, else at its top. Resolves with the folder, or null
// when either was closed.
function pickFolder(start) {
    if (!openFilePicker)
        return Promise.resolve(null);
    return listDrives(start).then((drives) => new Promise((resolve) => {
        let picked = false;
        guardOpenEcho();
        DFL.showModal(h(DriveModal, {
            drives,
            onPick: (from) => {
                picked = true;
                guardOpenEcho();
                fitFilePicker(openFilePicker(FOLDER_PICKER, from, false, true))
                    .then((result) => resolve(result?.realpath || result?.path || null))
                    .catch(() => resolve(null));
            },
        }), undefined, { fnOnClose: () => { if (!picked)
                resolve(null); } });
    })).catch(() => null);
}
// Picks a folder and copies or moves names there in the background, showing
// its progress. Resolves with the job's id and "" when it started, why it did
// not, or null when no folder was picked.
function chooseTransfer(names, mode, start) {
    if (!names.length)
        return Promise.resolve(null);
    return pickFolder(start).then((folder) => {
        if (!folder)
            return null;
        return transferRecordings(names, folder, mode).then((result) => {
            const error = result?.error ?? "";
            if (!error) {
                guardOpenEcho();
                DFL.showModal(h(TransferModal, null));
            }
            return { error, id: result?.id ?? undefined };
        });
    }).catch(() => null);
}
// The running copy or move, then how it ended. B or Close leaves it running in
// the background, where the panel's status card still shows it.
function TransferModal({ closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const state = useTransferState();
    const job = state?.transfer;
    if (!job)
        return h(DFL.ModalRoot, { closeModal }, h("div", { style: NOTE }, t("status.loading")));
    const line = transferLine(job);
    const percent = job.running ? job.percent : (job.cancelled || job.failed ? job.percent : 100);
    const title = job.running ? t(`transfer.${job.mode}.title`)
        : job.failed ? t("transfer.failed") : job.cancelled ? t(`transfer.${job.mode}.cancelled`) : t(`transfer.${job.mode}.done`);
    const detail = job.running ? t(line.key, line.values)
        : job.failed ? t("transfer.failed.count", { failed: job.failed, total: job.total })
            : t("transfer.count", { done: job.done, total: job.total });
    return h(DFL.ModalRoot, { closeModal }, h("div", { className: DFL.staticClasses.Title, style: MODAL_TITLE }, title), h("div", { style: { ...NOTE, fontVariantNumeric: "tabular-nums", color: job.failed && !job.running ? ERROR_COLOR : NOTE.color } }, detail), h("div", { style: { height: "8px", borderRadius: "4px", background: "#3d4450", overflow: "hidden", margin: "10px 0" } }, h("div", { style: { height: "100%", width: `${percent}%`, background: "#1a9fff" } })), h("div", { style: { ...NOTE, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, t("transfer.folder", { folder: job.folder })), h(DFL.Focusable, { "flow-children": "row", style: { display: "flex", justifyContent: "flex-end", gap: "8px", marginTop: "16px" } }, job.running ? h(DFL.DialogButton, { style: PLAYER_BUTTON, onClick: () => { cancelTransfer().catch(() => { }); } }, t("transfer.cancel")) : null, h(DFL.DialogButton, { style: PLAYER_BUTTON, onClick: () => closeModal?.() }, job.running ? t("transfer.hide") : t("ok"))));
}
// Copy, move or delete the recording the player shows.
const OPTIONS_WIDTH = 360;
function OptionsModal({ onChoose, canDelete, busy, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const title = SP_REACT.useRef(null);
    SP_REACT.useLayoutEffect(() => narrowDialog(title.current, OPTIONS_WIDTH), []);
    const choose = (action) => {
        closeModal?.();
        onChoose(action);
    };
    const button = (action, disabled = false) => h(DFL.DialogButton, {
        style: { marginBottom: "8px" }, disabled, onClick: () => choose(action),
    }, t(action));
    return h(DFL.ModalRoot, { closeModal }, h("div", { ref: title, className: DFL.staticClasses.Title, style: MODAL_TITLE }, t("options")), h(DFL.Focusable, { "flow-children": "column" }, button("copy", busy), button("move", busy), canDelete ? button("delete") : null), busy ? h("div", { style: NOTE }, t("err.transfer_busy")) : null);
}
// With state events the job's progress comes twice a second; without them, or
// when they stop, it is asked for this often while the job runs.
const TRANSFER_ASK_MS = 1000;
// The backend's state while a modal is open, for the copy or move job: told by
// events, asked for while a job runs and no event came for a while.
function useTransferState() {
    const [state, setState] = SP_REACT.useState(null);
    const running = SP_REACT.useRef(false);
    SP_REACT.useEffect(() => {
        let alive = true;
        let seq = -1;
        let toldAt = 0;
        const take = (next) => {
            if (!alive || !next || next.seq < seq)
                return;
            seq = next.seq ?? seq;
            running.current = !!next.transfer?.running;
            // Events carry less than an answer; what they leave out is kept.
            setState((last) => ({ ...last, ...next }));
        };
        const ask = () => getState().then(take).catch(() => { });
        ask();
        const stop = listenState((next) => { toldAt = Date.now(); take(next); });
        const timer = setInterval(() => {
            if (running.current && Date.now() - toldAt >= TRANSFER_ASK_MS)
                ask();
        }, TRANSFER_ASK_MS);
        return () => { alive = false; stop(); clearInterval(timer); };
    }, []);
    return state;
}
// Height the player's title, hint/delete row, dialog padding and Steam's bars
// take from the screen, measured on Deck (534 px tall). Only until the player
// has measured what it really has: at 1500x844 it was 235.
const PLAYER_CHROME = 222;
const PLAYER_BUTTON = { width: "auto", minWidth: "80px", flex: "0 0 auto" };
// Plays items[index]; L1 and R1 step to the previous and next recording in the
// album's order (newest first), stopping at either end.
function PlayerModal({ items, index: startIndex, baseUrl, infos: shared = {}, onDelete, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const video = SP_REACT.useRef(null);
    const holder = SP_REACT.useRef(null);
    const slot = SP_REACT.useRef(null);
    const fullSlot = SP_REACT.useRef(null);
    // One video element for both the modal and the full window: it lives in this
    // box, and the box moves between the two. A new element for each place had to
    // load the file again, which showed black frames on every Y.
    const [box, setBox] = SP_REACT.useState(null);
    // The recording whose picture is on screen. After L1/R1 the last one stays on
    // top, paused, until the next one has its first frame, instead of black.
    const [shown, setShown] = SP_REACT.useState(null);
    const [index, setIndex] = SP_REACT.useState(startIndex);
    const [failed, setFailed] = SP_REACT.useState(false);
    // Damaged parts skipped in this recording (skipPast), and the last skip.
    const [skipped, setSkipped] = SP_REACT.useState(false);
    const lastSkip = SP_REACT.useRef(null);
    const [full, setFull] = SP_REACT.useState(false);
    // Tallest video box that keeps the dialog between Steam's top and bottom bars.
    const [boxMax, setBoxMax] = SP_REACT.useState(null);
    // Each recording's own size, once its metadata is in (for the full screen).
    const [sizes, setSizes] = SP_REACT.useState({});
    const item = items[index];
    const url = baseUrl + encodeURIComponent(item.name);
    // Size and frame rate after the title: what the list's cards already read, and
    // this one's and its neighbours' fetched ahead, so they come with the title on
    // L1/R1 instead of a moment after it.
    const [infos, setInfos] = SP_REACT.useState(() => ({ ...shared }));
    SP_REACT.useEffect(() => {
        for (const near of [index, index - 1, index + 1]) {
            const name = items[near]?.name;
            if (!name || name in infos)
                continue;
            fetch(`${baseUrl}meta/${encodeURIComponent(name)}`).then((r) => r.json())
                .then((info) => {
                shared[name] = info;
                setInfos((known) => ({ ...known, [name]: info }));
            }).catch(() => { });
        }
    }, [index]);
    // The date in the title's size; the method goes with the size and frame rate.
    const [date, method] = recordingLabel(item).split(" · ");
    const infoText = [method, videoLabel(infos[item.name])].filter(Boolean).join(" · ");
    const step = (by) => {
        const next = index + by;
        if (next < 0 || next >= items.length)
            return;
        setFailed(false);
        setSkipped(false);
        lastSkip.current = null;
        video.current?.pause();
        setIndex(next);
    };
    const toggle = () => {
        const element = video.current;
        if (!element)
            return;
        if (element.paused)
            element.play().catch(() => { });
        else
            element.pause();
    };
    const seek = (seconds) => {
        const element = video.current;
        if (!element || !Number.isFinite(element.duration))
            return;
        element.currentTime = Math.min(Math.max(element.currentTime + seconds, 0), element.duration);
    };
    const onDirection = (event) => {
        const button = event?.detail?.button;
        if (button === DFL.GamepadButton.DIR_LEFT)
            seek(-SEEK_SECONDS);
        else if (button === DFL.GamepadButton.DIR_RIGHT)
            seek(SEEK_SECONDS);
        // Full screen: up and down go nowhere, so focus cannot slip to Delete.
        else if (!full)
            return false;
        return true;
    };
    const onButtonDown = (event) => {
        const button = event?.detail?.button;
        if (button === DFL.GamepadButton.BUMPER_LEFT)
            step(-1);
        else if (button === DFL.GamepadButton.BUMPER_RIGHT)
            step(1);
    };
    // Y: the browser's fullscreen needs a real user gesture and refuses Steam's
    // button events, so the player covers the whole Steam window instead.
    const toggleFull = () => setFull((value) => !value);
    const onCancel = (event) => {
        if (!full)
            return false;
        event?.stopPropagation?.();
        toggleFull();
        return true;
    };
    const frameReady = () => setShown(url);
    const onVideoError = (event) => {
        const element = event?.target;
        const skip = element?.error?.code === MEDIA_ERR_DECODE
            ? skipPast(element.currentTime, element.duration, lastSkip.current) : null;
        if (!skip) {
            setFailed(true);
            frameReady();
            return;
        }
        lastSkip.current = skip;
        setSkipped(true);
        element.addEventListener("loadedmetadata", () => {
            element.currentTime = skip.target;
            element.play().catch(() => { });
        }, { once: true });
        element.load();
    };
    const page = holder.current?.ownerDocument;
    const view = page?.defaultView;
    // Full screen draws a video that fits one pixel to one (pixelExactBox);
    // otherwise, and before its size is known, it fills the box.
    const placeVideo = (src) => {
        const size = sizes[src];
        const exact = full && size && view
            ? pixelExactBox(size[0], size[1], view.innerWidth, view.innerHeight, view.devicePixelRatio) : null;
        return exact
            ? { position: "absolute", left: `${exact.left}px`, top: `${exact.top}px`, width: `${exact.width}px`, height: `${exact.height}px`, objectFit: "fill" }
            : { width: "100%", height: "100%", objectFit: "contain" };
    };
    const sizeKnown = (event) => {
        const { videoWidth, videoHeight } = event?.target || {};
        if (videoWidth > 0 && videoHeight > 0)
            setSizes((known) => ({ ...known, [url]: [videoWidth, videoHeight] }));
    };
    const previous = shown && shown !== url ? h("video", {
        key: shown,
        src: shown,
        muted: true,
        playsInline: true,
        style: { position: "absolute", inset: 0, zIndex: 1, background: "#000", ...placeVideo(shown) },
    }) : null;
    const renderVideo = () => [previous, h("video", {
            key: url,
            ref: video,
            src: url,
            autoPlay: true,
            controls: true,
            // The file is already on the device; Download only copied it to ~/Downloads.
            // Picture-in-picture has no window to float in on game mode, and the
            // fullscreen button is replaced by Y (full window).
            controlsList: "nodownload nofullscreen",
            disablePictureInPicture: true,
            playsInline: true,
            onLoadedMetadata: sizeKnown,
            onLoadedData: frameReady,
            onError: onVideoError,
            style: { background: "#000", display: "block", ...placeVideo(url) },
        })];
    // Steam's window, not this plugin's context. Known from the second render
    // on, which the box's layout effect brings before anything is painted.
    const screenWidth = page?.defaultView.innerWidth || 16;
    const screenHeight = page?.defaultView.innerHeight || 10;
    const remove = () => {
        if (!onDelete)
            return;
        closeModal?.();
        onDelete(item);
    };
    // Copy or move this recording. A move that went through closes the player,
    // as its file has left the save folder; the list behind it follows.
    const transferState = useTransferState();
    const transfer = transferState?.transfer;
    const [notice, setNotice] = SP_REACT.useState("");
    const [movingJob, setMovingJob] = SP_REACT.useState(null);
    const options = () => {
        if (full)
            return;
        guardOpenEcho();
        DFL.showModal(h(OptionsModal, {
            canDelete: !!onDelete,
            busy: !!transfer?.running,
            onChoose: (action) => (action === "delete" ? remove() : startTransfer(action)),
        }));
    };
    const startTransfer = (mode) => {
        setNotice("");
        chooseTransfer([item.name], mode, transferState?.transfer_start || transferState?.output_dir || "").then((started) => {
            if (started?.error)
                setNotice(t(`err.${started.error}`));
            else if (started && mode === "move" && started.id !== undefined)
                setMovingJob(started.id);
        });
    };
    SP_REACT.useEffect(() => {
        if (movingJob === null || !transfer || transfer.id !== movingJob || transfer.running)
            return;
        setMovingJob(null);
        if (transfer.done)
            closeModal?.();
    }, [movingJob, transfer?.id, transfer?.running]);
    // The video box gets what the rest of the dialog leaves between Steam's bars.
    // One pixel spare: offset sizes are whole pixels, and the title line is not
    // (35.33 px with its 20 and 16 px text), so the dialog ran a fraction of a pixel
    // past the scroller, which then moved it on each focus change and touch drag.
    SP_REACT.useLayoutEffect(() => {
        const fit = fitPlayerDialog(holder.current, (dialog) => dialog.offsetHeight - slot.current.offsetHeight + 1);
        if (fit?.box > 0)
            setBoxMax(fit.box);
        return fit?.restore;
    }, []);
    SP_REACT.useLayoutEffect(() => {
        const element = holder.current.ownerDocument.createElement("div");
        element.style.width = "100%";
        element.style.height = "100%";
        element.style.position = "relative";
        setBox(element);
    }, []);
    // Moved in one step (appendChild), so the video keeps playing: the browser
    // pauses a media element only when it is still out of the page afterwards.
    SP_REACT.useLayoutEffect(() => {
        const target = full ? fullSlot.current : slot.current;
        if (box && target && box.parentNode !== target)
            target.appendChild(box);
    }, [box, full, page]);
    // Stop loading when the modal goes away. A layout cleanup runs before React
    // takes the videos out of the box (and clears the video ref); a plain
    // effect's cleanup would find neither.
    SP_REACT.useLayoutEffect(() => () => {
        box?.querySelectorAll("video").forEach((element) => {
            element.pause();
            element.removeAttribute("src");
            element.load();
        });
    }, [box]);
    return h(DFL.ModalRoot, { closeModal }, 
    // One line on Deck's screen: Steam's Title class is 22 px, and at that size the
    // date, method, size, frame rate and counter (606 px) did not fit its 573 px.
    // Anything still too long ends in an ellipsis instead of a second line.
    h("div", { className: DFL.staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: "6px", display: "flex", alignItems: "center", gap: "12px", fontSize: "20px" } }, h("span", { style: { flex: "1 1 auto", minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, date, infoText ? h("span", { style: { color: "#8b929a", fontSize: "16px" } }, ` · ${infoText}`) : null), h("span", { style: { color: "#8b929a", flex: "0 0 auto", fontVariantNumeric: "tabular-nums" } }, `${index + 1} / ${items.length}`)), h(DFL.Focusable, {
        onActivate: toggle,
        onGamepadDirection: onDirection,
        onButtonDown,
        onOptionsButton: toggleFull,
        onMenuButton: options,
        onMenuActionDescription: full ? undefined : t("options"),
        onOptionsActionDescription: t("player.fullscreen"),
        onSecondaryButton: full ? undefined : remove,
        onSecondaryActionDescription: onDelete && !full ? t("delete") : undefined,
        onCancelButton: onCancel,
        noFocusRing: false,
    }, h("div", { ref: holder }, 
    // The video box takes what the title and the hint/delete row leave
    // between Steam's bars (boxMax, fitPlayerDialog). Sized by the screen's shape, which recordings share, and not by the
    // video: a new video has no size until its metadata loads, and sizing
    // by it made the modal shrink and grow back on L1/R1.
    h("div", { ref: slot, style: {
            width: "100%",
            aspectRatio: `${screenWidth} / ${screenHeight}`,
            maxHeight: boxMax ? `${boxMax}px` : `calc(100vh - ${PLAYER_CHROME}px)`,
            background: "#000",
        } }))), box ? SP_REACTDOM.createPortal(renderVideo(), box) : null, 
    // Kept in the page and only hidden, so the box never leaves the document.
    page ? SP_REACTDOM.createPortal(h("div", {
        ref: fullSlot,
        style: { position: "fixed", inset: 0, zIndex: 10000, background: "#000", display: full ? "block" : "none" },
    }), page.body) : null, h("div", { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", marginTop: "8px" } }, h("div", { style: notice ? { ...NOTE, color: ERROR_COLOR } : NOTE }, notice || t(failed ? "player.error" : skipped ? "player.skipped" : "player.hint")), 
    // Hidden but kept while full: removing it shortened the modal, which
    // moved the video up and down while Steam's focus ring stayed where it
    // was. Up and down are blocked while full, so focus cannot reach it.
    h(DFL.DialogButton, {
        style: { ...PLAYER_BUTTON, minWidth: "100px", visibility: full ? "hidden" : "visible" },
        onClick: options,
    }, t("options"))));
}

// Layer 6: the recordings list, and the ways into the player.

function openRecordings() {
    listRecordings().then((data) => {
        guardOpenEcho();
        DFL.showModal(h(RecordingsModal, { data }));
    }).catch(() => { });
}
// The player straight away, with the whole list for L1/R1. A recording that is
// no longer in the save folder (deleted, or the folder changed) opens the list.
let lastOpenAt = 0;
const LAST_OPEN_DEDUPE_MS = 500;
function openLastRecording(path) {
    const at = Date.now();
    if (at - lastOpenAt < LAST_OPEN_DEDUPE_MS || at - menuReturnedAt < MENU_ECHO_MS)
        return;
    lastOpenAt = at;
    // Focus comes back to this row when the panel is rebuilt after the modal.
    markMenuOpen("last");
    listRecordings().then((data) => {
        const items = data?.items ?? [];
        const index = items.findIndex((item) => item.name === basename(path));
        guardOpenEcho();
        if (index < 0) {
            DFL.showModal(h(RecordingsModal, { data }));
            return;
        }
        DFL.showModal(h(PlayerModal, {
            items, baseUrl: data.base_url ?? "", index,
            onDelete: (item) => confirmDelete(item, () => { }),
        }));
    }).catch(() => { });
}
const ALBUM_CSS = `
.sr-card { box-sizing: border-box; border-radius: 6px; padding: 4px; outline: 2px solid transparent; }
.sr-card.gpfocus { outline-color: #ffffff; background: rgba(255, 255, 255, 0.08); }
.sr-card.sr-selected { outline-color: #1a9fff; background: rgba(26, 159, 255, 0.16); }
.sr-card.sr-selected.gpfocus { outline-color: #ffffff; }
.sr-thumb { position: relative; aspect-ratio: 16 / 10; background: #23262e; border-radius: 4px; overflow: hidden; }
.sr-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.sr-duration { position: absolute; right: 4px; bottom: 4px; padding: 0 4px; border-radius: 3px;
  background: rgba(0, 0, 0, 0.75); color: #fff; font-size: 11px; line-height: 16px; }
.sr-check { position: absolute; left: 4px; top: 4px; width: 20px; height: 20px; box-sizing: border-box;
  border-radius: 50%; border: 2px solid #fff; background: rgba(0, 0, 0, 0.45);
  color: #fff; font-size: 13px; line-height: 16px; text-align: center; font-weight: bold; }
.sr-card.sr-selected .sr-check { background: #1a9fff; border-color: #1a9fff; }
.sr-recovering { display: flex; align-items: center; justify-content: center; color: #8b929a; font-size: 13px; }
.sr-caption { font-size: 12px; line-height: 16px; margin-top: 4px; color: #dcdedf; }
.sr-caption span { color: #8b929a; }
.sr-head { display: flex; align-items: center; gap: 12px; height: 40px; margin-bottom: 12px; }
.sr-actions { flex: 1 1 auto; min-width: 0; display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.sr-fit { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sr-bar { height: 6px; border-radius: 3px; background: #3d4450; overflow: hidden; margin-top: 4px; }
.sr-bar div { height: 100%; background: #1a9fff; }
`;
// The title line keeps one height whether it holds the selection's buttons, a
// running copy or move, or the hint: the cards below never move, and Steam's
// focus box stays on the card it was on.
const ACTION_BUTTON = { width: "auto", minWidth: "72px", flex: "0 0 auto", height: "36px", minHeight: 0, padding: "0 14px" };
function AlbumCard({ item, baseUrl, columns, infos, selecting, selected, onOpen, onDelete, onSelect, onCancel, onButtonDown }) {
    const [info, setInfo] = SP_REACT.useState(infos[item.name] ?? null);
    const duration = info?.duration;
    const name = encodeURIComponent(item.name);
    // The thumbnail request makes the frame and the length, size and frame rate; then
    // read them. The card shows the length; the size and frame rate are kept for the
    // player, which shows them with the title.
    const onLoad = () => fetch(`${baseUrl}meta/${name}`).then((r) => r.json())
        .then((known) => { infos[item.name] = known; setInfo(known); }).catch(() => { });
    const [date, method] = recordingLabel(item).split(" · ");
    return h(DFL.Focusable, {
        className: selected ? "sr-card sr-selected" : "sr-card",
        // The cards and the gaps between them fill the row exactly, so it stays
        // centered; a last row that is short keeps the same card size.
        style: { flex: `0 0 calc((100% - ${(columns - 1) * ALBUM_GAP}px) / ${columns})` },
        // The menu button starts and ends a selection. While selecting, A picks the
        // card and B leaves the selection, not the list.
        onActivate: selecting ? onSelect : onOpen,
        onOKActionDescription: selecting ? t("select") : t("play"),
        onSecondaryButton: selecting ? undefined : onDelete,
        onSecondaryActionDescription: selecting ? undefined : t("delete"),
        onMenuButton: selecting ? onCancel : onSelect,
        onMenuActionDescription: t("options"),
        onCancelButton: onCancel,
        onButtonDown,
    }, h("div", { className: "sr-thumb" }, h("img", { src: `${baseUrl}thumb/${name}`, loading: "lazy", onLoad }), selecting ? h("div", { className: "sr-check" }, selected ? "✓" : "") : null, duration ? h("div", { className: "sr-duration" }, durationLabel(duration)) : null), h("div", { className: "sr-caption" }, date || item.name, h("br"), h("span", null, [method, sizeLabel(item.size)].filter(Boolean).join(" · "))));
}
// A capture left on a drive that was pulled out (the backend's leftover_captures):
// shown first, being saved, waiting for the recording now to end, or failed.
// Nothing to play or pick; only a failed one can be deleted, with X.
function RecoveringCard({ item, columns, onCancel, onButtonDown, onDelete }) {
    const [date] = recordingLabel(item).split(" · ");
    const failed = item.status === "failed";
    const label = t(failed ? "recovering.failed" : item.status === "waiting" ? "recovering.waiting" : "recovering");
    return h(DFL.Focusable, {
        className: "sr-card",
        style: { flex: `0 0 calc((100% - ${(columns - 1) * ALBUM_GAP}px) / ${columns})` },
        onActivate: () => { },
        onSecondaryButton: failed ? onDelete : undefined,
        onSecondaryActionDescription: failed ? t("delete") : undefined,
        onCancelButton: onCancel,
        onButtonDown,
    }, h("div", { className: "sr-thumb sr-recovering", style: failed ? { color: ERROR_COLOR } : undefined }, label), h("div", { className: "sr-caption" }, date || item.name, h("br"), h("span", null, label)));
}
function RecordingsModal({ data, closeModal }) {
    const [items, setItems] = SP_REACT.useState(data?.items ?? []);
    const [recovering, setRecovering] = SP_REACT.useState(data?.recovering ?? []);
    const baseUrl = data?.base_url ?? "";
    // Each recording's meta by name, filled by the cards and the player.
    const infos = SP_REACT.useRef({}).current;
    // The menu button starts a selection of recordings to copy or move; B or the
    // menu button again ends it.
    const [selecting, setSelecting] = SP_REACT.useState(false);
    const [selected, setSelected] = SP_REACT.useState(() => new Set());
    // Why the last copy or move did not start.
    const [notice, setNotice] = SP_REACT.useState("");
    const state = useTransferState();
    const transfer = state?.transfer;
    const line = transferLine(transfer);
    const remove = (item) => confirmDelete(item, (left) => setItems(left ?? items.filter((i) => i.name !== item.name)));
    const play = (item) => {
        guardOpenEcho();
        DFL.showModal(h(PlayerModal, { items, baseUrl, infos, index: items.indexOf(item), onDelete: remove }));
    };
    const endSelection = () => {
        setSelecting(false);
        setSelected(new Set());
    };
    const select = (item) => {
        setSelecting(true);
        setNotice("");
        setSelected((last) => toggleSelected(last, item.name));
    };
    const onCancel = (event) => {
        if (!selecting)
            return false;
        event?.stopPropagation?.();
        endSelection();
        return true;
    };
    const names = selectedNames(items, selected);
    const start = (mode) => {
        setNotice("");
        chooseTransfer(names, mode, state?.transfer_start || state?.output_dir || "").then((started) => {
            if (started?.error)
                setNotice(t(`err.${started.error}`));
            else if (started)
                endSelection();
        });
    };
    // Deletes the selection after asking, one by one, then reads the list again.
    const removeSelected = () => {
        const doomed = names;
        guardOpenEcho();
        DFL.showModal(h(GuardedConfirmModal, {
            strTitle: t("delete.many.title", { count: doomed.length }),
            strDescription: t("delete.many.body"),
            strOKButtonText: t("delete"),
            onOK: () => doomed.reduce((done, name) => done.then(() => deleteRecording(name).catch(() => null)), Promise.resolve())
                .then(() => listRecordings())
                .then((next) => {
                if (next?.items)
                    setItems(next.items);
                endSelection();
            })
                .catch(() => { }),
        }));
    };
    // A page at a time; the player still gets every recording.
    const [page, setPage] = SP_REACT.useState(0);
    const pages = pageCount(items.length);
    const current = clampPage(page, items.length);
    const shown = items.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);
    // Steam keeps focus and the scroll where they were on the new page.
    const turnPage = (by) => setPage(clampPage(current + by, items.length));
    const onButtonDown = (event) => {
        const button = event?.detail?.button;
        if (button === DFL.GamepadButton.BUMPER_LEFT)
            turnPage(-1);
        else if (button === DFL.GamepadButton.BUMPER_RIGHT)
            turnPage(1);
    };
    // A capture that could not be recovered goes after asking.
    const removeLeftover = (item) => {
        guardOpenEcho();
        DFL.showModal(h(GuardedConfirmModal, {
            strTitle: t("recovering.delete.title"),
            strDescription: t("recovering.delete.body"),
            strOKButtonText: t("delete"),
            onOK: () => deleteLeftover(item.folder).then((next) => {
                if (next?.items)
                    setItems(next.items);
                if (next?.recovering)
                    setRecovering(next.recovering);
            }).catch(() => { }),
        }));
    };
    // Read again when a save ends (finished counts it, status leaves "saving")
    // while captures are being recovered: each comes in as its recording.
    SP_REACT.useEffect(() => {
        if (!recovering.length || !state || state.status === "saving")
            return;
        listRecordings().then((next) => {
            if (!next?.items)
                return;
            setItems(next.items);
            setRecovering(next.recovering ?? []);
        }).catch(() => { });
    }, [state?.status, state?.finished]);
    // A move takes recordings out of the save folder: the list follows each one.
    const moved = transfer?.mode === "move" ? `${transfer.id}:${transfer.done}:${transfer.running}` : "";
    SP_REACT.useEffect(() => {
        if (!moved)
            return;
        listRecordings().then((next) => {
            const left = next?.items;
            if (!left)
                return;
            setItems(left);
            setSelected((last) => new Set(selectedNames(left, last)));
        }).catch(() => { });
    }, [moved]);
    SP_REACT.useEffect(markModalShown, []);
    const title = SP_REACT.useRef(null);
    const [columns, setColumns] = SP_REACT.useState(ALBUM_COLUMNS);
    // As wide as the player, then as many columns as fit cards of Deck's size.
    SP_REACT.useLayoutEffect(() => {
        const fit = fitPlayerDialog(title.current);
        const width = title.current.offsetWidth;
        setColumns(albumColumns(width));
        return fit?.restore;
    }, []);
    // Rows of cards, so up/down and left/right move like a grid.
    const rows = [];
    const cards = current === 0 ? [...recovering.map((item) => ({ ...item, recovering: true })), ...shown] : shown;
    for (let i = 0; i < cards.length; i += columns)
        rows.push(cards.slice(i, i + columns));
    const button = (label, onClick, disabled = false) => h(DFL.DialogButton, { style: ACTION_BUTTON, onClick, disabled, onCancelButton: onCancel }, label);
    return h(DFL.ModalRoot, { closeModal }, h("style", null, ALBUM_CSS), h("div", { ref: title, className: "sr-head" }, h("div", { className: DFL.staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: 0, flex: "0 0 auto" } }, t("recordings")), selecting ? h(DFL.Focusable, { className: "sr-actions", "flow-children": "row", onCancelButton: onCancel }, h("div", { className: "sr-fit", style: NOTE }, t("select.count", { count: names.length })), button(t("copy"), () => start("copy"), !names.length || !!line), button(t("move"), () => start("move"), !names.length || !!line), button(t("delete"), removeSelected, !names.length || !!line), 
    // This page: all of it, or, when it all is, none of it.
    button(t("select.all"), () => setSelected((last) => togglePage(last, shown.map((item) => item.name)))))
        : items.length ? h("div", { className: "sr-actions" }, line ? h("div", { style: { flex: "0 1 260px", minWidth: 0 } }, h("div", { className: "sr-fit", style: { ...NOTE, fontVariantNumeric: "tabular-nums" } }, t(line.key, line.values)), h("div", { className: "sr-bar" }, h("div", { style: { width: `${line.values.percent}%` } })))
            : pages > 1 ? h("div", { className: "sr-fit", style: { ...NOTE, fontVariantNumeric: "tabular-nums" } }, t("page.hint", { page: current + 1, pages })) : null) : null), 
    // Steam's footer already shows A, X, the menu button and B; only an empty
    // folder needs a line.
    items.length || recovering.length ? null : h("div", { style: { ...NOTE, marginBottom: "10px" } }, t("recordings.empty")), notice ? h("div", { style: { ...NOTE, color: ERROR_COLOR, marginBottom: "10px" } }, notice) : null, ...rows.map((row) => h(DFL.Focusable, {
        key: row[0].name,
        "flow-children": "row",
        style: { display: "flex", gap: `${ALBUM_GAP}px`, marginBottom: `${ALBUM_GAP}px` },
    }, ...row.map((item) => item.recovering ? h(RecoveringCard, { key: item.name, item, columns, onCancel, onButtonDown, onDelete: () => removeLeftover(item) }) : h(AlbumCard, {
        key: item.name, item, baseUrl, columns, infos, selecting,
        selected: selected.has(item.name),
        onOpen: () => play(item),
        onDelete: () => remove(item),
        onSelect: () => select(item),
        onCancel,
        onButtonDown,
    })))), pages > 1 ? h(DFL.Focusable, {
        "flow-children": "row",
        style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "12px" },
        onCancelButton: onCancel,
        onButtonDown,
    }, h(DFL.DialogButton, { style: ACTION_BUTTON, disabled: current === 0, onClick: () => turnPage(-1) }, t("page.prev")), h("div", { style: { ...NOTE, fontVariantNumeric: "tabular-nums" } }, t("page.count", { page: current + 1, pages })), h(DFL.DialogButton, { style: ACTION_BUTTON, disabled: current === pages - 1, onClick: () => turnPage(1) }, t("page.next"))) : null);
}

// Layer 6: the color test pattern.

// A full-screen color test pattern over the Steam UI, to compare captures with
// known values. Drawn at the screen's real pixel size; tap or wait to close it.
const PATTERN_ID = "screen-recorder-test-pattern";
const PATTERN_SECONDS = 60;
function drawTestPattern(ctx, width, height) {
    const y = (v) => Math.round(v * height / 800);
    const bars = (top, bottom, level) => {
        const colors = [[1, 1, 1], [1, 1, 0], [0, 1, 1], [0, 1, 0], [1, 0, 1], [1, 0, 0], [0, 0, 1], [0, 0, 0]];
        colors.forEach(([r, g, b], n) => {
            ctx.fillStyle = `rgb(${r * level}, ${g * level}, ${b * level})`;
            const x0 = Math.round(n * width / colors.length);
            ctx.fillRect(x0, y(top), Math.round((n + 1) * width / colors.length) - x0, y(bottom) - y(top));
        });
    };
    const steps = (top, bottom, values) => {
        values.forEach((v, n) => {
            ctx.fillStyle = `rgb(${v}, ${v}, ${v})`;
            const x0 = Math.round(n * width / values.length);
            ctx.fillRect(x0, y(top), Math.round((n + 1) * width / values.length) - x0, y(bottom) - y(top));
        });
    };
    const ramp = (top, bottom, [r, g, b]) => {
        for (let x = 0; x < width; x++) {
            const v = Math.round(x * 255 / (width - 1));
            ctx.fillStyle = `rgb(${v * r}, ${v * g}, ${v * b})`;
            ctx.fillRect(x, y(top), 1, y(bottom) - y(top));
        }
    };
    bars(0, 180, 255);
    bars(180, 300, 191);
    steps(300, 420, Array.from({ length: 16 }, (_, n) => Math.round(n * 255 / 15)));
    steps(420, 500, Array.from({ length: 16 }, (_, n) => n * 2));
    steps(500, 580, Array.from({ length: 16 }, (_, n) => 225 + n * 2));
    ramp(580, 650, [1, 1, 1]);
    ramp(650, 700, [1, 0, 0]);
    ramp(700, 750, [0, 1, 0]);
    ramp(750, 800, [0, 0, 1]);
}
function showTestPattern() {
    const win = DFL.findSP?.()?.window ?? window;
    const doc = win.document;
    doc.getElementById(PATTERN_ID)?.remove();
    const overlay = doc.createElement("div");
    overlay.id = PATTERN_ID;
    overlay.style.cssText = "position:fixed;inset:0;z-index:2147483647;background:#000;cursor:none;";
    const canvas = doc.createElement("canvas");
    const ratio = win.devicePixelRatio || 1;
    canvas.width = Math.round(win.innerWidth * ratio);
    canvas.height = Math.round(win.innerHeight * ratio);
    canvas.style.cssText = "width:100%;height:100%;display:block;image-rendering:pixelated;";
    drawTestPattern(canvas.getContext("2d"), canvas.width, canvas.height);
    overlay.append(canvas);
    let timer = null;
    const close = () => {
        clearTimeout(timer);
        overlay.remove();
    };
    overlay.addEventListener("pointerdown", close);
    timer = setTimeout(close, PATTERN_SECONDS * 1000);
    doc.body.append(overlay);
    DFL.Navigation?.CloseSideMenus?.();
}

// Layer 6: toasts, the watch that raises them, and the icon in Decky's list.
const WATCH_MS = 2000;
// With state events, which a lost connection drops, asking only makes up for those.
const EVENT_WATCH_MS = 5000;
// The Quick Access menu builds the panel anew each time it opens, and Steam puts
// focus back by place: drawn first without its rows, focus would land elsewhere,
// so the panel is drawn from its last state right away.
let cachedState = null;
function rememberState(state) {
    cachedState = state;
}
function RecordIcon() {
    return h("svg", { width: "1em", height: "1em", viewBox: "0 0 24 24", fill: "currentColor" }, h("circle", { cx: 12, cy: 12, r: 10, fill: "none", stroke: "currentColor", strokeWidth: 2 }), h("circle", { cx: 12, cy: 12, r: 5 }));
}
// The icon in Decky's plugin list turns red while recording. Each time the list
// appears it asks for the state, and the panel and the recording watcher tell
// it right away when the state changes.
const listIconListeners = new Set();
// The newest state the icon has shown, and the newest the watch has read: an
// answer that comes after a newer event must not undo it.
let iconSeq = 0;
let iconCapturing = null;
let watchSeq = 0;
function notifyListIcon(state) {
    if (state?.seq < iconSeq)
        return;
    iconSeq = state?.seq ?? iconSeq;
    const capturing = !!(state && state.capturing);
    iconCapturing = capturing;
    listIconListeners.forEach((listener) => listener(capturing));
}
function PluginListIcon() {
    const [capturing, setCapturing] = SP_REACT.useState(!!cachedState?.capturing);
    SP_REACT.useEffect(() => {
        listIconListeners.add(setCapturing);
        // Newer than the panel's last state, where an event came since.
        if (iconCapturing !== null)
            setCapturing(iconCapturing);
        getState().then(notifyListIcon).catch(() => { });
        return () => { listIconListeners.delete(setCapturing); };
    }, []);
    return h("span", { style: { display: "flex", color: capturing ? RECORDING_COLOR : undefined } }, h(RecordIcon, null));
}
function toast(title, body) {
    toaster?.toast?.({ title, body });
}
// Toasts must also work with the Quick Access menu closed, when the panel is gone.
// The backend is asked only while a recording runs and for a short while after it
// is saved, not the whole time the plugin is loaded.
const WATCH_IDLE_MS = 10000;
let watchTimer = null;
let watchPeriod = 0;
// Whether the backend, as it last answered, sends state events.
let backendSends = false;
let watchIdleSince = 0;
let seenFinished = null;
let seenErrorCount = null;
// A comparison saves several recordings; their toasts wait for the end and
// become one (the failure toast, if any step failed).
let comparing = false;
let compareSaved = 0;
let compareError = "";
const busy = (s) => s.status !== "idle" || !!s.compare_step;
// One state, asked for or told: raises the toasts for what changed since the last
// one. They are totals, so a state seen twice, or one missed, changes nothing but
// when. Quiet outside a watch: only what was seen is brought up to date.
function observe(s, quiet) {
    if (s.seq < watchSeq)
        return;
    watchSeq = s.seq ?? watchSeq;
    const saved = seenFinished !== null ? Math.max(s.finished - seenFinished, 0) : 0;
    const failed = seenErrorCount !== null && s.error && s.error_count > seenErrorCount;
    if (s.compare_step || comparing) {
        compareSaved += saved;
        if (failed)
            compareError = s.error;
        comparing = !!s.compare_step;
        if (!comparing) {
            if (quiet) ;
            else if (compareError)
                toast(t("toast.failed"), t(`err.${compareError}`));
            else if (compareSaved)
                toast(t("toast.compared"), t("toast.compared.body", { count: compareSaved }));
            compareSaved = 0;
            compareError = "";
        }
    }
    else if (!quiet) {
        if (saved)
            toast(t("toast.saved"), basename(s.last_file));
        if (failed)
            toast(t("toast.failed"), t(`err.${s.error}`));
    }
    notifyListIcon(s);
    seenFinished = s.finished;
    seenErrorCount = s.error_count;
    if (busy(s)) {
        watchIdleSince = 0;
    }
    else if (!watchIdleSince) {
        watchIdleSince = Date.now();
    }
    else if (Date.now() - watchIdleSince >= WATCH_IDLE_MS) {
        stopWatching();
    }
}
function checkRecording() {
    return getState().then((s) => {
        if (!(s.seq < watchSeq))
            backendSends = s.events === true;
        observe(s, false);
        setWatchPeriod();
        return s;
    }).catch(() => null);
}
// A state the backend sent. One that shows work starts the watch, as an answer
// would; outside a watch nothing is raised, as nothing was asked for then.
function stateTold(s) {
    if (busy(s))
        watchRecording();
    observe(s, !watchTimer);
}
const period = () => eventsHeard() && backendSends ? EVENT_WATCH_MS : WATCH_MS;
// A running watch takes the period that fits what the backend last said.
function setWatchPeriod() {
    if (!watchTimer || watchPeriod === period())
        return;
    clearInterval(watchTimer);
    watchPeriod = period();
    watchTimer = setInterval(checkRecording, watchPeriod);
}
function watchRecording() {
    if (watchTimer)
        return;
    watchIdleSince = 0;
    watchPeriod = period();
    watchTimer = setInterval(checkRecording, watchPeriod);
}
function stopWatching() {
    clearInterval(watchTimer);
    watchTimer = null;
}

// Layer 7: the Quick Access panel.

// A slider moves at once; the backend hears the value once it stops moving.
// Until the backend has stored it, states from polls (or from saving an earlier
// value) still carry the old number and would make the slider jump back, so the
// value being set wins over theirs. One entry per slider, by pref name.
const SLIDER_SAVE_MS = 300;
const sliderTimers = {};
const pendingPrefs = {};
function saveSlider(key, save, value, current, setS) {
    pendingPrefs[key] = value;
    setS(current);
    clearTimeout(sliderTimers[key]);
    sliderTimers[key] = setTimeout(() => save(value).then((saved) => {
        // Stored, and no newer value since: the backend's number is right again.
        if (pendingPrefs[key] === value && saved?.prefs?.[key] === value)
            delete pendingPrefs[key];
        setS(saved);
    }).catch(() => {
        delete pendingPrefs[key];
    }), SLIDER_SAVE_MS);
}
// Decky's folder picker (FileSelectionType.FOLDER); missing on old Decky versions.
const POLL_MS = 1000;
const TICK_MS = 250;
function Note({ color, children }) {
    return h("div", { style: { ...NOTE, ...(color ? { color } : {}) } }, children);
}
// Steam's color for a disabled Field's description (read from its stylesheet,
// 2026-11-19); a note under a disabled dropdown matches the toggles' own lines.
const DISABLED_NOTE_COLOR = "rgb(103, 112, 123)";
// Errors of a save folder whose drive is gone, under which Mount Again shows
// when the folder is on a card or USB drive (the state's output_removable).
const DRIVE_ERRORS = ["drive_removed", "output_missing", "remount_failed"];
function OptionNote({ divider, disabled, children }) {
    return h("div", { style: {
            ...NOTE,
            ...(disabled ? { color: DISABLED_NOTE_COLOR } : {}),
            ...(divider ? { paddingBottom: "12px", borderBottom: "1px solid rgba(255, 255, 255, 0.12)" } : {}),
        } }, children);
}
function Chevron({ up }) {
    return h("svg", { viewBox: "0 0 24 24", width: 18, height: 18, style: { display: "block" } }, h("path", { d: up ? "M6 15l6-6 6 6" : "M6 9l6 6 6-6", fill: "none", stroke: "currentColor",
        strokeWidth: 2.5, strokeLinecap: "round", strokeLinejoin: "round" }));
}
function Row(child) {
    return h(DFL.PanelSectionRow, null, child);
}
// Information that the d-pad can land on: Steam only moves (and scrolls) between
// focusable items, so plain text below the last control could only be reached by
// touch.
function InfoRow(props, ...children) {
    return Row(h(DFL.Field, {
        focusable: true,
        childrenLayout: "below",
        childrenContainerWidth: "max",
        bottomSeparator: "none",
        ...props,
    }, ...children));
}
// Whether the tools section is unfolded; kept across panel remounts and sessions.
const TOOLS_OPEN_KEY = "screen-recorder.tools-open";
function loadToolsOpen() {
    try {
        return localStorage.getItem(TOOLS_OPEN_KEY) === "1";
    }
    catch {
        return false;
    }
}
function saveToolsOpen(open) {
    try {
        localStorage.setItem(TOOLS_OPEN_KEY, open ? "1" : "0");
    }
    catch {
        // Only a convenience; the section just opens folded next time.
    }
}
function App() {
    const [s, setState] = SP_REACT.useState(cachedState);
    const setS = SP_REACT.useCallback((received) => {
        const next = withPendingPrefs(received, pendingPrefs);
        // When the backend measured elapsed, so the timer can run on between polls.
        next.received_at = Date.now();
        rememberState(next);
        notifyListIcon(next);
        setState(next);
    }, []);
    const [now, setNow] = SP_REACT.useState(Date.now());
    const pinnedTop = SP_REACT.useRef(null);
    // Where the top block rests below the scroller's top edge, measured unpinned.
    const [pinOffset, setPinOffset] = SP_REACT.useState(null);
    const [toolsOpen, setToolsOpen] = SP_REACT.useState(loadToolsOpen);
    // Mount Again is running; the button stays off until it answers.
    const [remounting, setRemounting] = SP_REACT.useState(false);
    const remount = () => {
        setRemounting(true);
        remountSaveFolder().then(setS).catch(() => { }).finally(() => setRemounting(false));
    };
    const toggleTools = SP_REACT.useCallback(() => setToolsOpen((open) => {
        saveToolsOpen(!open);
        return !open;
    }), []);
    const capturing = !!(s && s.capturing);
    SP_REACT.useEffect(() => {
        if (!capturing)
            return undefined;
        const timer = setInterval(() => setNow(Date.now()), TICK_MS);
        return () => clearInterval(timer);
    }, [capturing]);
    SP_REACT.useEffect(() => {
        if (!capturing) {
            setPinOffset(null);
            return;
        }
        if (pinOffset !== null)
            return;
        const element = pinnedTop.current;
        const scroller = findScroller(element);
        if (!element || !scroller)
            return;
        const top = element.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
        setPinOffset(Math.max(Math.round(top), 0));
    }, [capturing, pinOffset]);
    // Rows Steam scrolls into view must not end up under the pinned top: the
    // scroller's scroll-padding-top keeps them below it.
    SP_REACT.useEffect(() => {
        const element = pinnedTop.current;
        const scroller = findScroller(element);
        if (pinOffset === null || !scroller)
            return undefined;
        const saved = scroller.style.scrollPaddingTop;
        scroller.style.scrollPaddingTop = `${element.offsetHeight}px`;
        return () => { scroller.style.scrollPaddingTop = saved; };
    }, [pinOffset, s?.error]);
    const refresh = SP_REACT.useCallback(() => getState().then((next) => {
        if (next.status !== "idle")
            watchRecording();
        setS(next);
    }).catch(() => { }), [setS]);
    SP_REACT.useEffect(() => {
        refresh();
        const timer = setInterval(refresh, POLL_MS);
        return () => clearInterval(timer);
    }, [refresh]);
    // Note when the panel mounts or shows again, for the record button's guard.
    SP_REACT.useEffect(() => {
        notePanelShown();
        const page = DFL.findSP?.()?.window?.document;
        if (!page)
            return undefined;
        const onVisibility = () => {
            if (page.visibilityState === "visible")
                notePanelShown();
        };
        page.addEventListener("visibilitychange", onVisibility);
        return () => page.removeEventListener("visibilitychange", onVisibility);
    }, []);
    // Built anew after a menu or modal: back to where the panel was scrolled,
    // before it is drawn (layout effects run before the focus effect below).
    SP_REACT.useLayoutEffect(() => {
        const recent = menuOpenId && Date.now() - menuOpenedAt < MENU_RETURN_MS;
        const scroller = findScroller(panelTop);
        if (recent && scroller && menuScrollTop !== null)
            scroller.scrollTop = menuScrollTop;
    }, []);
    // Built anew after a menu or modal: hand focus back to what opened it.
    SP_REACT.useEffect(() => {
        const id = menuOpenId;
        const recent = id && Date.now() - menuOpenedAt < MENU_RETURN_MS;
        forgetMenu();
        // Back from a menu or modal: the opener takes focus and is shown.
        return recent ? focusOnceShown(slotElements[id]) : resetPanelScroll();
    }, []);
    const choose = (call, value) => call(value).then(setS).catch(() => { });
    if (!s) {
        return ScrollPanel(h(DFL.PanelSection, null, TopGroup(Row(h("div", { style: { ...CARD, background: "rgba(255, 255, 255, 0.06)" } }, h("div", { style: { display: "flex", alignItems: "center", gap: "10px" } }, h("div", { style: { ...DOT, background: IDLE_COLOR } }), h("div", { style: { fontWeight: "bold", color: "#d6dade" } }, t("status.loading"))))), Row(h(DFL.ButtonItem, { layout: "below", disabled: true }, t("action.start"))))));
    }
    const recording = s.status === "recording";
    const idle = s.status === "idle";
    // The card shows recording from the moment the video is written, even while
    // the backend still checks that the capture started.
    const elapsed = s.elapsed + Math.max(now - (s.received_at || now), 0) / 1000;
    const method = s.prefs.method;
    const qualityOptions = ["preset_ultra", "preset_default", "preset_medium", "preset_low", "preset_custom"]
        .map((key) => ({ data: key === "preset_custom" ? "custom" : key, label: t(key) }));
    const custom = s.prefs.quality === "custom";
    const [minMbps, maxMbps] = s.custom_mbps_range || [2, 50];
    const changeCustomMbps = (value) => saveSlider("custom_mbps", setCustomMbps, value, s, setS);
    // HDR brightness, for KMS on Deck OLED's panel or an external HDR display: the
    // game's peak brightness in 10-nit steps up to the display's own peak, and the
    // paper white as a toggle: off 203 (the default), on "Keep Highlights" 300. The
    // peak shown is the one in use (the display's when unset). Hidden while Steam's
    // HDR is off; shown as before when that setting cannot be read.
    const showHdr = method === "kms" && s.hdr_settings && steamHdrEnabled() !== false;
    const [minPeak, maxPeak] = s.hdr_peak_range || [400, 1000];
    const peakValue = "hdr_peak" in pendingPrefs ? pendingPrefs.hdr_peak : (s.hdr_peak ?? maxPeak);
    const [paperWhiteOff, paperWhiteOn] = s.paper_whites || [203, 300];
    const keepHighlights = s.prefs.hdr_paper_white === paperWhiteOn;
    const showRgb10Retry = idle && method === "kms" && s.hdr_rgb10_failed;
    const hdrNarrow = method === "kms" && s.original_color && s.original_color_warning === "hdr_narrow";
    // The same monitor with an HDR game in front: its picture keeps its colors.
    const hdrNarrowGame = method === "kms" && s.original_color && s.original_color_warning === "hdr_narrow.game";
    const changeHdrPeak = (value) => saveSlider("hdr_peak", setHdrPeak, value, s, setS);
    const toggle = () => {
        if (Date.now() - panelShownAt < RECORD_GUARD_MS)
            return undefined;
        watchRecording();
        // The menu goes first, so the recording does not show it closing.
        if (!recording && s.prefs.close_on_start)
            DFL.Navigation?.CloseSideMenus?.();
        return (recording ? stopRecording() : startRecording()).then(setS).catch(() => { });
    };
    const accent = capturing ? RECORDING_COLOR : IDLE_COLOR;
    const transfer = transferLine(s.transfer);
    return ScrollPanel(
    // While recording, the status card and the stop button stay pinned at the
    // top of the panel; the rest scrolls under them.
    h("div", { ref: pinnedTop, style: capturing && pinOffset !== null ? pinnedTopStyle(pinOffset) : undefined }, h(DFL.PanelSection, null, TopGroup(Row(h("div", { style: { ...CARD, background: capturing ? "rgba(255, 107, 107, 0.15)" : "rgba(255, 255, 255, 0.06)" } }, h("div", { style: { display: "flex", alignItems: "center", gap: "10px" } }, h("div", { style: { ...DOT, background: accent } }), h("div", null, h("div", { style: { fontWeight: "bold", color: capturing ? "#ffffff" : "#d6dade" } }, t(capturing ? "status.recording.short" : `status.${s.status}`)), capturing ? h(Note, null, t("active", { width: s.size[0], height: s.size[1], rate: mbps(s.kbps) })) : null, capturing ? h(Note, null, `${s.fps} FPS ${s.hdr && s.hdr !== "external_sdr" ? "HDR → SDR" : "SDR"}`) : null, 
    // On its own line: appended above it wrapped next to the timer.
    capturing && ["plain", "external", "external_sdr"].includes(s.hdr) ? h(Note, null, t(`hdr.${s.hdr}`)) : null, s.compare_step ? h(Note, null, t("compare.step", {
        index: s.compare_index, steps: s.compare_steps, method: t(`method.${s.compare_step}`),
    })) : null, 
    // A copy or move runs beside a recording or on its own.
    transfer ? h(Note, null, t(transfer.key, transfer.values)) : null)), capturing ? h("div", { style: { fontSize: "22px", fontWeight: "bold", fontVariantNumeric: "tabular-nums", color: RECORDING_COLOR } }, formatTime(Math.floor(elapsed))) : null)), 
    // Idle, the option below closes the group with its line; while capturing
    // it is hidden, and the stop button takes the line.
    Row(h(Slot, { id: "toggle" }, h(DFL.ButtonItem, { layout: "below", bottomSeparator: capturing ? "standard" : "none", disabled: (!idle && !recording) || (idle && !!s.compare_step), onClick: toggle }, t(capturing ? "action.stop" : "action.start")))), 
    // Hidden while capturing, so the pinned top stays small.
    capturing ? null : Row(h(Slot, { id: "closeOnStart" }, h(DFL.ToggleField, {
        label: t("close_on_start"),
        bottomSeparator: "standard",
        disabled: !idle,
        checked: !!s.prefs.close_on_start,
        onChange: (enabled) => setCloseOnStart(enabled).then(setS),
    }))), s.error ? Row(h(Note, { color: ERROR_COLOR }, t(`err.${s.error}`) + (s.error_detail ? ` (${s.error_detail})` : ""))) : null, DRIVE_ERRORS.includes(s.error) && idle && s.output_removable ? Row(h(DFL.ButtonItem, { layout: "below", disabled: remounting, onClick: remount }, t("remount"))) : null, s.error ? Row(h(DFL.ButtonItem, { layout: "below", onClick: () => clearError().then(setS) }, t("dismiss"))) : null, 
    // 10-bit HDR input failed: recordings use NV12 until this retry. Under the
    // start button, where it is seen before recording; hidden while capturing.
    showRgb10Retry ? Row(h(Note, { color: ERROR_COLOR }, t("hdr.rgb10.failed"))) : null, showRgb10Retry ? Row(h(Slot, { id: "rgb10Retry" }, h(DFL.ButtonItem, {
        layout: "below",
        description: t("hdr.rgb10.retry.note"),
        onClick: () => retryRgb10().then(setS).catch(() => { }),
    }, t("hdr.rgb10.retry")))) : null))), h(DFL.PanelSection, { title: t("section.settings") }, Row(h(Slot, { id: "method", menu: true }, h(DFL.DropdownItem, {
        label: t("method"),
        bottomSeparator: "none",
        disabled: !idle,
        rgOptions: ["kms", "pw"].map((data) => ({ data, label: t(`method.${data}`) })),
        selectedOption: method,
        onChange: (option) => choose(setMethod, option.data),
    }))), Row(h(OptionNote, { divider: true, disabled: !idle }, t(`method.${method}.note`))), 
    // Hidden where the backend has nothing to change (unknown vibrancy range).
    method === "kms" && s.original_color ? Row(h(Slot, { id: "original" }, h(DFL.ToggleField, {
        label: t("original.label"),
        // An HDR output gamescope treats as narrow gamut: no setting gives the
        // original colors, on or off, so the warning comes first.
        description: hdrNarrow || hdrNarrowGame ? h("div", null, h("div", { style: { color: hdrNarrow ? WARN_COLOR : undefined, marginBottom: "4px" } }, t(hdrNarrow ? "original.warn.hdr_narrow" : "original.warn.hdr_narrow.game")), t(`original.note.${s.original_color}`)) : t(`original.note.${s.original_color}`),
        bottomSeparator: hdrNarrow ? "none" : "standard",
        disabled: !idle,
        checked: s.prefs.kms_original_color,
        onChange: (enabled) => setKmsOriginalColor(enabled).then(setS),
    }))) : null, hdrNarrow ? Row(h(Slot, { id: "openHdr" }, h(DFL.ButtonItem, {
        layout: "below",
        disabled: !idle,
        onClick: openHdrSettings,
    }, t("original.warn.open")))) : null, showHdr ? Row(h(Slot, { id: "hdrPeak" }, h(DFL.SliderField, {
        label: t("hdr.peak"),
        bottomSeparator: "none",
        disabled: !idle,
        value: peakValue,
        min: minPeak,
        max: maxPeak,
        step: 10,
        showValue: true,
        valueSuffix: " nits",
        onChange: changeHdrPeak,
    }))) : null, showHdr ? Row(h(OptionNote, { divider: true, disabled: !idle }, t("hdr.note"))) : null, showHdr ? Row(h(Slot, { id: "hdrPaperWhite" }, h(DFL.ToggleField, {
        label: t("hdr.white"),
        description: t(keepHighlights ? "hdr.white.300.note" : "hdr.white.203.note"),
        bottomSeparator: "standard",
        disabled: !idle,
        checked: keepHighlights,
        onChange: (enabled) => choose(setHdrPaperWhite, enabled ? paperWhiteOn : paperWhiteOff),
    }))) : null, Row(h(Slot, { id: "quality", menu: true }, h(DFL.DropdownItem, {
        label: t("quality"),
        bottomSeparator: "none",
        disabled: !idle,
        rgOptions: qualityOptions,
        selectedOption: s.prefs.quality,
        onChange: (option) => choose(setQuality, option.data),
    }))), custom ? Row(h(Slot, { id: "customMbps" }, h(DFL.SliderField, {
        label: t("bitrate.custom"),
        bottomSeparator: "none",
        disabled: !idle,
        value: s.prefs.custom_mbps,
        min: minMbps,
        max: maxMbps,
        step: 1,
        showValue: true,
        valueSuffix: " Mbps",
        onChange: changeCustomMbps,
    }))) : null, Row(h(OptionNote, { divider: true, disabled: !idle }, custom
        ? t("bitrate.custom.note", { rate: s.prefs.custom_mbps })
        : t("bitrate", { rate: mbps(s.preview_kbps["800"]), rate1080: mbps(s.preview_kbps["1080"]) }))), Row(h(Slot, { id: "fps", menu: true }, h(DFL.DropdownItem, {
        label: t("fps"),
        bottomSeparator: "none",
        disabled: !idle,
        rgOptions: [60, 30].map((data) => ({ data, label: `${data} FPS` })),
        selectedOption: s.prefs.fps,
        onChange: (option) => choose(setFps, option.data),
    }))), Row(h(OptionNote, { divider: true, disabled: !idle }, t("fps.note"))), Row(h(Slot, { id: "mic" }, h(DFL.ToggleField, {
        label: t("mic"),
        // Mic off: this is the last setting, and its line sits above the tools button.
        // Mic on: its options follow as one group, without a line.
        bottomSeparator: s.prefs.mic ? "none" : "standard",
        disabled: !idle,
        checked: s.prefs.mic,
        onChange: (enabled) => setMic(enabled).then(setS),
    }))), s.prefs.mic ? Row(h(Slot, { id: "micMono" }, h(DFL.ToggleField, {
        label: t("mic.mono"),
        description: t("mic.mono.note"),
        bottomSeparator: "none",
        disabled: !idle,
        checked: s.prefs.mic_mono,
        onChange: (enabled) => setMicMono(enabled).then(setS),
    }))) : null, s.prefs.mic ? Row(h(Slot, { id: "micMode" }, h(DFL.ToggleField, {
        label: t("mic.separate"),
        bottomSeparator: "none",
        disabled: !idle,
        checked: s.prefs.mic_mode === "separate",
        onChange: (enabled) => setMicMode(enabled ? "separate" : "mix").then(setS),
    }))) : null, s.prefs.mic ? Row(h(OptionNote, { divider: true, disabled: !idle }, t(`mic.note.${s.prefs.mic_mode}`))) : null, 
    // The tools stay in the settings section, with no section gap above them.
    // The button folds them away.
    // The line under the button only closes the folded section.
    Row(h(DFL.ButtonItem, { layout: "below", bottomSeparator: toolsOpen ? "none" : "standard", onClick: toggleTools }, h("div", { style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "6px" } }, t("section.tools"), h(Chevron, { up: toolsOpen })))), toolsOpen ? h(SP_REACT.Fragment, null, Row(h(DFL.ButtonItem, {
        layout: "below",
        bottomSeparator: "none",
        disabled: !idle || !!s.compare_step,
        onClick: () => {
            watchRecording();
            // The menu goes first, as with the start button's option.
            DFL.Navigation?.CloseSideMenus?.();
            startComparison().then(setS).catch(() => { });
        },
    }, t("compare"))), Row(h(OptionNote, { divider: true, disabled: !idle || !!s.compare_step }, t("compare.note"))), Row(h(DFL.ButtonItem, { layout: "below", bottomSeparator: "none", onClick: showTestPattern }, t("pattern"))), Row(h(OptionNote, { divider: true }, t("pattern.note")))) : null), h(DFL.PanelSection, { title: t("section.saved") }, ScrollGroup(InfoRow({ key: "folder" }, h(Note, null, s.output_dir), s.free_gb !== null ? h(Note, null, t("free", { gb: s.free_gb })) : null, 
    // FAT32 holds no file of 4 GiB: a long recording stops there.
    s.output_fat32 ? h("div", { style: { ...NOTE, color: WARN_COLOR } }, t("folder.fat32")) : null), 
    // The drive choice and the picker are modals too. Browsing can outlast
    // MENU_RETURN_MS, so the return is marked again when they close,
    // keeping the first scroll.
    typeof openFilePicker === "function" ? Row(h(Slot, { key: "change", id: "change", menu: true }, h(DFL.ButtonItem, {
        layout: "below",
        bottomSeparator: "none",
        disabled: !idle || !!s.compare_step,
        onClick: () => pickFolder(s.output_dir)
            .finally(() => {
            if (menuOpenId !== "change")
                return;
            restartMenuReturn();
        })
            .then((folder) => (folder ? setOutputDir(folder).then(setS) : null))
            .catch(() => { }),
    }, t("folder.change")))) : null, s.output_dir_custom ? Row(h(DFL.ButtonItem, {
        key: "default",
        layout: "below",
        bottomSeparator: "none",
        disabled: !idle || !!s.compare_step,
        onClick: () => setOutputDir("").then(setS).catch(() => { }),
    }, t("folder.default"))) : null, 
    // Opens the player on this recording; A on a Field may also arrive as a
    // click, so the second call within a moment is dropped.
    // The newest recording in the save folder, also after a restart.
    s.latest_file ? Row(h(Slot, { key: "last", id: "last" }, h(DFL.Field, {
        focusable: true,
        childrenLayout: "below",
        childrenContainerWidth: "max",
        bottomSeparator: "none",
        onActivate: () => openLastRecording(s.latest_file),
        onClick: () => openLastRecording(s.latest_file),
    }, h(Note, null, t("last")), h("div", { style: FILE_NAME }, basename(s.latest_file))))) : null, 
    // A modal hides the menu and the panel is built anew; as a "menu" slot
    // the button gets focus back afterwards, like the dropdowns.
    Row(h(Slot, { key: "recordings", id: "recordings", menu: true }, h(DFL.ButtonItem, {
        layout: "below",
        bottomSeparator: "none",
        onClick: openRecordings,
    }, t("recordings")))))));
}

// Layer 8: what starts and stops with the plugin. A module imports only from lower
// layers (the number at the top of each), which tests/js/imports.test.mjs keeps.
var index = definePlugin(() => {
    // Heard by the plugin, not the panel: toasts come with the menu closed too.
    const stopListening = listenState(stateTold);
    // One look at load sets what counts as new, then watch only if something runs.
    checkRecording().then((s) => {
        if (s && s.status !== "idle")
            watchRecording();
    });
    watchDisplaySettings();
    return {
        name: {"name":"Screen Recorder"}.name,
        content: h(App, null),
        icon: h(PluginListIcon, null),
        onDismount() {
            stopListening();
            stopWatching();
            unwatchDisplaySettings();
        },
    };
});

export { index as default };
//# sourceMappingURL=index.js.map
