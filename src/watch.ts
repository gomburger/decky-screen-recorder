// Layer 6: toasts, the watch that raises them, and the icon in Decky's list.

import { toaster } from "@decky/api";
import { useEffect, useState } from "react";
import { eventsHeard, getState } from "./backend";
import { basename } from "./pure";
import { RECORDING_COLOR, h, t } from "./shared";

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

function RecordIcon() {
    return h("svg", { width: "1em", height: "1em", viewBox: "0 0 24 24", fill: "currentColor" },
        h("circle", { cx: 12, cy: 12, r: 10, fill: "none", stroke: "currentColor", strokeWidth: 2 }),
        h("circle", { cx: 12, cy: 12, r: 5 }));
}

// The icon in Decky's plugin list turns red while recording. Each time the list
// appears it asks for the state, and the panel and the recording watcher tell
// it right away when the state changes.
const listIconListeners = new Set<(capturing: boolean) => void>();

// The newest state the icon has shown, and the newest the watch has read: an
// answer that comes after a newer event must not undo it.
let iconSeq = 0;
let iconCapturing: boolean | null = null;
let watchSeq = 0;

export function notifyListIcon(state: any) {
    if (state?.seq < iconSeq) return;
    iconSeq = state?.seq ?? iconSeq;
    const capturing = !!(state && state.capturing);
    iconCapturing = capturing;
    listIconListeners.forEach((listener) => listener(capturing));
}

export function PluginListIcon() {
    const [capturing, setCapturing] = useState(!!cachedState?.capturing);
    useEffect(() => {
        listIconListeners.add(setCapturing);
        // Newer than the panel's last state, where an event came since.
        if (iconCapturing !== null) setCapturing(iconCapturing);
        getState().then(notifyListIcon).catch(() => {});
        return () => { listIconListeners.delete(setCapturing); };
    }, []);
    return h("span", { style: { display: "flex", color: capturing ? RECORDING_COLOR : undefined } }, h(RecordIcon, null));
}

function toast(title: string, body: string) {
    toaster?.toast?.({ title, body });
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

const busy = (s: any) => s.status !== "idle" || !!s.compare_step;

// One state, asked for or told: raises the toasts for what changed since the last
// one. They are totals, so a state seen twice, or one missed, changes nothing but
// when. Quiet outside a watch: only what was seen is brought up to date.
function observe(s: any, quiet: boolean) {
    if (s.seq < watchSeq) return;
    watchSeq = s.seq ?? watchSeq;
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
        if (saved) toast(t("toast.saved"), basename(s.last_file));
        if (failed) toast(t("toast.failed"), t(`err.${s.error}`));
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
