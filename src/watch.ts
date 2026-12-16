// Layer 6: toasts, the watch that raises them, and the icons in Decky's list and Steam's header.

import { toaster } from "@decky/api";
import { Focusable, Navigation } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { eventsHeard, getState, stopRecording } from "./backend";
import { basename } from "./pure";
import { DOT, LineIcon, h, shutter, t } from "./shared";
import { holdMenuBlur, holdSystemButtons, playRecordingSound, takeSteamFocus } from "./steam-internals";

const WATCH_MS = 2000;
// With state events, which a lost connection drops, asking only makes up for those.
const EVENT_WATCH_MS = 5000;

// The Quick Access menu builds the panel anew each time it opens, and Steam puts
// focus back by place: drawn first without its rows, focus would land elsewhere,
// so the panel is drawn from its last state right away.
export let cachedState: any = null;

export function rememberState(state: any) {
    cachedState = state;
}

// Steam's header shows an icon while recording (HeaderIcon). Each time the header
// appears it asks for the state, and the panel and the recording watcher tell it
// right away when the state changes.
const capturingListeners = new Set<(capturing: boolean) => void>();

// The newest state the icon has shown, and the newest the watch has read: an
// answer that comes after a newer event must not undo it.
let iconSeq = 0;
let iconCapturing: boolean | null = null;
let watchSeq = 0;

export function notifyCapturing(state: any) {
    if (state?.seq < iconSeq) return;
    iconSeq = state?.seq ?? iconSeq;
    const capturing = !!(state && state.capturing);
    iconCapturing = capturing;
    capturingListeners.forEach((listener) => listener(capturing));
}

function useCapturing() {
    const [capturing, setCapturing] = useState(!!cachedState?.capturing);
    useEffect(() => {
        capturingListeners.add(setCapturing);
        // Newer than the panel's last state, where an event came since.
        if (iconCapturing !== null) setCapturing(iconCapturing);
        getState().then(notifyCapturing).catch(() => {});
        return () => { capturingListeners.delete(setCapturing); };
    }, []);
    return capturing;
}

// In Steam's header while recording (addHeaderIcon): as Steam's own it can be focused,
// turns white then, and stops the recording when pressed. Its dot blinks as Steam's
// does each time the header comes up: out and back three times, then it stays.
const HEADER_ICON_STYLE = `
.sr-header-icon { width: 40px; height: 40px; display: flex; align-items: center; justify-content: center; cursor: pointer; }
.sr-header-icon:hover { background: #ffffff4d; }
.sr-header-icon.gpfocus { background: #fff; }
.sr-header-dot { animation: sr-header-blink 1.5s cubic-bezier(0.5, 0, 1, 1) 6 alternate; }
@keyframes sr-header-blink { from { opacity: 1; } to { opacity: 0; } }`;

function HeaderStopButton() {
    const element = useRef<HTMLElement | null>(null);
    useLayoutEffect(() => () => {
        // Gone while focused, as after a press: the battery next to it takes the
        // focus, which would else be nowhere.
        const next = element.current?.classList.contains("gpfocus") && element.current.nextElementSibling;
        if (next) setTimeout(() => takeSteamFocus(next as HTMLElement));
    }, []);
    return h(Focusable, {
        ref: element,
        className: "sr-header-icon",
        noFocusRing: true,
        role: "button",
        "aria-label": t("action.stop"),
        onOKActionDescription: t("action.stop"),
        onActivate: () => { stopRecording().catch(() => {}); },
    },
        h("style", null, HEADER_ICON_STYLE),
        h("div", { className: "sr-header-dot", style: { ...DOT, background: "#d94126", border: "0.5px solid #000", boxShadow: "0 0 4px 4px #ff000040" } }));
}

export function HeaderIcon() {
    return useCapturing() ? h(HeaderStopButton, null) : null;
}

// The same while recording: Steam's header, above the list, tells that.
export function PluginListIcon() {
    return h("span", { style: { display: "flex" } }, h(LineIcon, { shapes: shutter(), size: "1em" }));
}

function toast(title: string, body: string, silent = false) {
    toaster?.toast?.({ title, body, ...(silent ? { playSound: false } : {}) });
}

// Toasts must also work with the Quick Access menu closed, when the panel is gone.
// The backend is asked only while a recording runs and for a short while after it
// is saved, not the whole time the plugin is loaded.
const WATCH_IDLE_MS = 10000;
let watchTimer: any = null;
let watchPeriod = 0;
// Whether the backend, as it last answered, sends state events.
let backendSends = false;
let watchIdleSince = 0;
let seenFinished: number | null = null;
let seenErrorCount: number | null = null;
// A comparison saves several recordings; their toasts wait for the end and
// become one (the failure toast, if any step failed).
let comparing = false;
let compareSaved = 0;
let compareError = "";

let seenEnded: number | null = null;
let seenShortcutStarts: number | null = null;

const busy = (s: any) => s.status !== "idle" || !!s.compare_step;
// From before the first frame. A comparison goes through the methods one by one.
// An answer has the method among its prefs, an event by itself (watch_state).
const recordsKms = (s: any) => ["starting", "recording"].includes(s.status)
    && (s.compare_step || s.method || s.prefs?.method) === "kms";

// One state, asked for or told: raises the toasts for what changed since the last
// one. They are totals, so a state seen twice, or one missed, changes nothing but
// when. Quiet outside a watch: only what was seen is brought up to date.
function observe(s: any, quiet: boolean) {
    if (s.seq < watchSeq) return;
    watchSeq = s.seq ?? watchSeq;
    holdMenuBlur(recordsKms(s));
    holdSystemButtons(!!s.shortcut_held);
    const sounds = !!(s.sounds ?? s.prefs?.sounds);
    if (!quiet && sounds && seenEnded !== null && s.ended > seenEnded) playRecordingSound("stop");
    seenEnded = s.ended;
    // The shortcut started one: what the record button does here, done here.
    if (!quiet && seenShortcutStarts !== null && s.shortcut_starts > seenShortcutStarts) {
        if (sounds) playRecordingSound("start");
        if (s.close_on_start ?? s.prefs?.close_on_start) Navigation?.CloseSideMenus?.();
    }
    seenShortcutStarts = s.shortcut_starts;
    const saved = seenFinished !== null ? Math.max(s.finished - seenFinished, 0) : 0;
    const failed = seenErrorCount !== null && s.error && s.error_count > seenErrorCount;
    if (s.compare_step || comparing) {
        compareSaved += saved;
        if (failed) compareError = s.error;
        comparing = !!s.compare_step;
        if (!comparing) {
            if (quiet) { /* nothing to tell */ }
            else if (compareError) toast(t("toast.failed"), t(`err.${compareError}`));
            else if (compareSaved) toast(t("toast.compared"), t("toast.compared.body", { count: compareSaved }));
            compareSaved = 0;
            compareError = "";
        }
    }
    else if (!quiet) {
        // The stop sound has just said it.
        // A sleep's recording is saved as any other, with why it ended instead of its name.
        const slept = failed && s.error === "slept";
        // Only one saved as asked can go untold.
        const told = (s.saved_toast ?? s.prefs?.saved_toast) !== false;
        if (saved && (slept || told)) toast(t("toast.saved"), slept ? t("err.slept") : basename(s.last_file), sounds);
        if (failed && !(slept && saved)) toast(t("toast.failed"), t(`err.${s.error}`));
    }
    notifyCapturing(s);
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

export function checkRecording() {
    return getState().then((s: any) => {
        if (!(s.seq < watchSeq)) backendSends = s.events === true;
        observe(s, false);
        setWatchPeriod();
        return s;
    }).catch(() => null);
}

// A state the backend sent. One that shows work starts the watch, as an answer
// would; outside a watch nothing is raised, as nothing was asked for then.
export function stateTold(s: any) {
    if (busy(s)) watchRecording();
    observe(s, !watchTimer);
}

const period = () => eventsHeard() && backendSends ? EVENT_WATCH_MS : WATCH_MS;

// A running watch takes the period that fits what the backend last said.
function setWatchPeriod() {
    if (!watchTimer || watchPeriod === period()) return;
    clearInterval(watchTimer);
    watchPeriod = period();
    watchTimer = setInterval(checkRecording, watchPeriod);
}

export function watchRecording() {
    if (watchTimer) return;
    watchIdleSince = 0;
    watchPeriod = period();
    watchTimer = setInterval(checkRecording, watchPeriod);
}

export function stopWatching() {
    clearInterval(watchTimer);
    watchTimer = null;
}
