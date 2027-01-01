// Layer 6: toasts, the watch that raises them, and the icons in Decky's list and Steam's header.

import { toaster } from "@decky/api";
import { Focusable, Navigation } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { eventsHeard, getState, saveReplay, stopRecording } from "./backend";
import { SAVED_NOTES, basename } from "./pure";
import { DOT, DottedIcon, LineIcon, NEW_COLOR, REPLAY_ICON, h, shutter, t } from "./shared";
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

// Of the instant replay: an answer has it in one (replay_view), an event by itself.
const replayState = (s: any): string => s?.replay?.state ?? s?.replay ?? "off";
const replaySaving = (s: any): boolean => !!(s?.replay_saving ?? s?.replay?.saving);

// Steam's header shows an icon while recording, or while the instant replay keeps what
// is played (HeaderIcon): "recording", "replay", or "" for none.
// Each time the header appears it asks for the state, and the panel and the recording
// watcher tell it right away when the state changes.
type Header = "" | "recording" | "replay";
const headerOf = (s: any): Header => (s?.capturing ? "recording" : replayState(s) === "on" ? "replay" : "");
const headerListeners = new Set<(header: Header) => void>();

// The newest state the icon has shown, and the newest the watch has read: an
// answer that comes after a newer event must not undo it.
let iconSeq = 0;
let iconHeader: Header | null = null;
let watchSeq = 0;

// The plugin's new version, "" for none, for the icon in Decky's list, told along with the
// header's. An answer has it in one (update_view), an event by itself.
const versionOf = (s: any): string => s?.update?.version ?? s?.update ?? "";
let newVersion = "";
const versionListeners = new Set<(version: string) => void>();

export function notifyHeader(state: any) {
    if (state?.seq < iconSeq) return;
    iconSeq = state?.seq ?? iconSeq;
    const header = headerOf(state);
    iconHeader = header;
    headerListeners.forEach((listener) => listener(header));
    newVersion = versionOf(state);
    versionListeners.forEach((listener) => listener(newVersion));
}

function useHeader() {
    const [header, setHeader] = useState<Header>(headerOf(cachedState));
    useEffect(() => {
        headerListeners.add(setHeader);
        // Newer than the panel's last state, where an event came since.
        if (iconHeader !== null) setHeader(iconHeader);
        getState().then(notifyHeader).catch(() => {});
        return () => { headerListeners.delete(setHeader); };
    }, []);
    return header;
}

// In Steam's header (addHeaderIcon): as Steam's own it can be focused, turns white then,
// and stops the recording when pressed, or saves the replay. The recording's dot blinks
// as Steam's does each time the header comes up: out and back three times, then it
// stays. The replay's, there for hours, does not.
const HEADER_ICON_STYLE = `
.sr-header-icon { width: 40px; height: 40px; display: flex; align-items: center; justify-content: center; cursor: pointer; color: #fff; }
.sr-header-icon:hover { background: #ffffff4d; }
.sr-header-icon.gpfocus { background: #fff; color: #0e141b; }
.sr-header-dot { animation: sr-header-blink 1.5s cubic-bezier(0.5, 0, 1, 1) 6 alternate; }
@keyframes sr-header-blink { from { opacity: 1; } to { opacity: 0; } }`;

function HeaderButton({ label, onPress, children }: any) {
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
        "aria-label": label,
        onOKActionDescription: label,
        onActivate: onPress,
    }, h("style", null, HEADER_ICON_STYLE), children);
}

export function HeaderIcon() {
    const header = useHeader();
    if (!header) return null;
    if (header === "recording") {
        return h(HeaderButton, { key: "stop", label: t("action.stop"), onPress: () => { stopRecording().catch(() => {}); } },
            h("div", { className: "sr-header-dot", style: { ...DOT, background: "#d94126", border: "0.5px solid #000", boxShadow: "0 0 4px 4px #ff000040" } }));
    }
    return h(HeaderButton, { key: "replay", label: t("replay.save.clip"), onPress: () => { askReplay(); } },
        h(LineIcon, { shapes: REPLAY_ICON }));
}

// The same while recording: Steam's header, above the list, tells that. With a dot while
// there is a new version of the plugin.
export function PluginListIcon() {
    const [version, setVersion] = useState(newVersion);
    useEffect(() => {
        versionListeners.add(setVersion);
        setVersion(newVersion);
        return () => { versionListeners.delete(setVersion); };
    }, []);
    return h("span", { style: { display: "flex" } }, version
        ? h(DottedIcon, { shapes: shutter(), size: "1em", color: NEW_COLOR, label: t("update.new", { version }) })
        : h(LineIcon, { shapes: shutter(), size: "1em" }));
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
let seenEnded: number | null = null;
let seenShortcutStarts: number | null = null;
let seenReplayRequests: number | null = null;
let seenReplaysSaved: number | null = null;
let seenScreenshots: number | null = null;

// The replay goes on for hours, and tells of itself with events: it is asked about only
// while a clip is saved, or where there are no events.
export const busy = (s: any) => s.status !== "idle" || replaySaving(s)
    || (["starting", "on"].includes(replayState(s)) && !(eventsHeard() && backendSends));
// From before the first frame.
// An answer has the method among its prefs, an event by itself (watch_state).
const recordsKms = (s: any) => ["starting", "recording"].includes(s.status)
    && (s.method || s.prefs?.method) === "kms";
// Not with the original colors off, which leaves the screen as it is: for as long as the
// replay goes on, that is Steam's blur too.
const keepsKms = (s: any) => ["starting", "on"].includes(replayState(s)) && (s.method || s.prefs?.method) === "kms"
    && (s.original_colors || s.prefs?.original_colors) !== "off";

// One state, asked for or told: raises the toasts for what changed since the last
// one. They are totals, so a state seen twice, or one missed, changes nothing but
// when. Quiet outside a watch: only what was seen is brought up to date.
function observe(s: any, quiet: boolean) {
    if (s.seq < watchSeq) return;
    watchSeq = s.seq ?? watchSeq;
    holdMenuBlur(recordsKms(s) || keepsKms(s));
    holdSystemButtons(!!s.shortcut_held);
    const sounds = s.sounds ?? s.prefs?.sounds ?? {};
    if (!quiet && sounds.stop && seenEnded !== null && s.ended > seenEnded) playRecordingSound("stop");
    seenEnded = s.ended;
    // The shortcut started one: what the record button does here, done here.
    if (!quiet && seenShortcutStarts !== null && s.shortcut_starts > seenShortcutStarts) {
        if (sounds.start) playRecordingSound("start");
        if (s.close_on_start ?? s.prefs?.close_on_start) Navigation?.CloseSideMenus?.();
    }
    seenShortcutStarts = s.shortcut_starts;
    // The replay goes on without a watch, so what comes of it is told without one too:
    // the sound as a clip is asked for, by whatever button, and a toast once it is saved.
    if (sounds.replay && seenReplayRequests !== null && s.replay_requests > seenReplayRequests) playRecordingSound("highlight");
    seenReplayRequests = s.replay_requests;
    const clips = seenReplaysSaved !== null ? Math.max(s.replays_saved - seenReplaysSaved, 0) || 0 : 0;
    seenReplaysSaved = s.replays_saved;
    // Only one saved as asked can go untold.
    const told = (s.saved_toast ?? s.prefs?.saved_toast) !== false;
    const newError = seenErrorCount !== null && s.error && s.error_count > seenErrorCount;
    const replayFailed = newError && s.error.startsWith("replay_");
    // Saved, but not where it was to be: that instead of its name.
    const elsewhere = replayFailed && s.error === "replay_elsewhere";
    if (elsewhere) toast(t("toast.replay"), t(`err.${s.error}`), sounds.replay && !!clips);
    else if (clips && told) toast(t("toast.replay"), basename(s.last_file), sounds.replay);
    // One that had waited for its drive is no clip of clips, and is told just now.
    const saved = seenFinished !== null ? Math.max(s.finished - seenFinished - (clips || Number(elsewhere)), 0) : 0;
    if (replayFailed && !elsewhere) toast(t("toast.replay.failed"), t(`err.${s.error}`));
    // A screenshot of an HDR game, at any time as well: "late" or "failed".
    const shot = s.screenshot;
    if (seenScreenshots !== null && shot?.count > seenScreenshots) toast(t(`toast.shot.${shot.what}`), t(`toast.shot.${shot.what}.note`));
    seenScreenshots = shot?.count ?? null;
    const failed = newError && !replayFailed;
    if (!quiet) {
        // The stop sound has just said it.
        // One a sleep ended is saved as any other, with that instead of its name (SAVED_NOTES).
        const noted = failed && SAVED_NOTES.includes(s.error);
        if (saved && (noted || told)) toast(t("toast.saved"), noted ? t(`err.${s.error}`) : basename(s.last_file), sounds.stop);
        if (failed && !(noted && saved)) toast(t("toast.failed"), t(`err.${s.error}`));
    }
    notifyHeader(s);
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

// Save what the replay keeps: the header's icon and the panel's button. Its answer is
// observed as an event would be, for where there are none.
export function askReplay() {
    return saveReplay().then(({ state }: any) => {
        stateTold(state);
        return state;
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
