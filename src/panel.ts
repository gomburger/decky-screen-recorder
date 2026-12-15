// Layer 7: the Quick Access panel.

import { ButtonItem, DropdownItem, Field, Navigation, PanelSection, PanelSectionRow, SliderField, ToggleField, findSP } from "@decky/ui";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { openFilePicker } from "@decky/api";
import { clearError, getState, remountSaveFolder, retryRgb10, setCustomMbps, setFps, setMaxHeight, setHdrPaperWhite, setHdrPeak, setOriginalColors, setMethod, setAudioCodec, setAudioKbps, setMic, setMicMode, setMicMono, setCloseOnStart, setShortcut, setSounds, setTools, setOutputDir, setQuality, startComparison, startRecording, stopRecording } from "./backend";
import { MENU_RETURN_MS, RECORD_GUARD_MS, ScrollGroup, ScrollPanel, Slot, TopGroup, findScroller, focusOnceShown, forgetMenu, menuOpenId, menuOpenedAt, menuScrollTop, notePanelShown, panelShownAt, panelTop, pinnedTopStyle, resetPanelScroll, restartMenuReturn, slotElements } from "./focus";
import { openLog } from "./log-view";
import { basename, formatTime, mbps, recordingLabel, sizeLabel, transferLine, withPendingPrefs } from "./pure";
import { openRemoveDrive, pickFolder } from "./player";
import { openLastRecording, openRecordings } from "./recordings";
import { openShortcut, shortcutGlyphs } from "./shortcut";
import { CARD, DOT, ERROR_COLOR, IDLE_COLOR, LineIcon, NOTE, RECORDING_COLOR, SOLID, WARN_COLOR, h, shutter, t } from "./shared";
import { openHdrSettings, playRecordingSound, steamHdrEnabled, takeSteamFocus } from "./steam-internals";
import { TabPage, TabRow, shownTabs, useTab } from "./tabs";
import { showTestPattern } from "./test-pattern";
import { cachedState, notifyListIcon, rememberState, watchRecording } from "./watch";

// A slider moves at once; the backend hears the value once it stops moving.
// Until the backend has stored it, states from polls (or from saving an earlier
// value) still carry the old number and would make the slider jump back, so the
// value being set wins over theirs. One entry per slider, by pref name.
const SLIDER_SAVE_MS = 300;
const sliderTimers: Record<string, any> = {};
const pendingPrefs: Record<string, any> = {};

function saveSlider(key: string, save: (value: number) => Promise<any>, value: number, current: any, setS: (state: any) => void) {
    pendingPrefs[key] = value;
    setS(current);
    clearTimeout(sliderTimers[key]);
    sliderTimers[key] = setTimeout(() => save(value).then((saved: any) => {
        // Stored, and no newer value since: the backend's number is right again.
        if (pendingPrefs[key] === value && saved?.prefs?.[key] === value) delete pendingPrefs[key];
        setS(saved);
    }).catch(() => {
        delete pendingPrefs[key];
    }), SLIDER_SAVE_MS);
}

const POLL_MS = 1000;
const TICK_MS = 250;

function Note({ color, children }: any) {
    return h("div", { style: { ...NOTE, ...(color ? { color } : {}) } }, children);
}

// Steam's color for a disabled Field's description (read from its stylesheet,
// 2026-11-19); a note under a disabled dropdown matches the toggles' own lines.
const DISABLED_NOTE_COLOR = "rgb(103, 112, 123)";
// Errors of a save folder whose drive is gone, under which Mount Again shows
// when the folder is on a card or USB drive (the state's output_removable).
const DRIVE_ERRORS = ["drive_removed", "output_missing", "remount_failed"];

function OptionNote({ divider, disabled, children }: any) {
    return h("div", { style: {
        ...NOTE,
        ...(disabled ? { color: DISABLED_NOTE_COLOR } : {}),
        ...(divider ? { paddingBottom: "12px", borderBottom: "1px solid rgba(255, 255, 255, 0.12)" } : {}),
    } }, children);
}

// The record button's as a camera's shutter; the last recording's, a video, and the
// list's, a stack of them; the save folder's, with the pencil that changes it.
const BUTTON_ICONS: Record<string, any[]> = {
    start: shutter(RECORDING_COLOR),
    stop: [["circle", { cx: 12, cy: 12, r: 9.5 }], ["rect", { x: 8, y: 8, width: 8, height: 8, rx: 1.2, ...SOLID }]],
    recordings: [["rect", { x: 2.5, y: 8.5, width: 19, height: 12.5, rx: 2 }], ["path", { d: "M5 5.2h14M7.5 2h9" }],
        ["path", { d: "M10 11.6v6.3l5.4-3.15z", ...SOLID }]],
    last: [["rect", { x: 2.5, y: 4.5, width: 19, height: 15, rx: 2.5 }], ["path", { d: "M10 8.2v7.6l6.2-3.8z", ...SOLID }]],
    folder: [["path", { d: "M21.5 10V9a2 2 0 0 0-2-2h-8.2L9.1 4H4.5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2H10" }],
        ["path", { d: "M13.2 21l.7-3.1 5.6-5.6a1.7 1.7 0 0 1 2.4 2.4l-5.6 5.6z" }]],
    eject: [["path", { d: "M12 4.5l7.5 9h-15z" }], ["path", { d: "M4.5 18.5h15" }]],
    log: [["path", { d: "M14 2.5H6.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8z" }], ["path", { d: "M14 2.5V8h5.5M8.5 12.5h7M8.5 16.5h5" }]],
};

function IconLabel({ icon, children }: any) {
    return h("div", { style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "9px" } },
        icon ? h(LineIcon, { shapes: BUTTON_ICONS[icon] }) : null, h("span", null, children));
}

// A button that also tells what it is about, under its name. Fainter by opacity: a
// focused button is light, its text dark. Into the button's wide sides, for long paths;
// without an icon it stands by itself, not on a button.
const DETAIL = { fontSize: "12px", lineHeight: "16px", opacity: 0.7 };

function DetailLabel({ icon, name, side, children }: any) {
    return h("div", { style: { display: "flex", alignItems: "center", gap: "10px", margin: icon ? "0 -10px" : 0, textAlign: "left" } },
        icon ? h(LineIcon, { shapes: BUTTON_ICONS[icon] }) : null,
        h("div", { style: { flex: 1, minWidth: 0 } },
            h("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "14px", lineHeight: "20px" } },
                h("span", null, name), side ? h("span", { style: DETAIL }, side) : null),
            h("div", { style: { ...DETAIL, overflowWrap: "anywhere" } }, children)));
}

function Row(child: any) {
    return h(PanelSectionRow, null, child);
}

// Information that the d-pad can land on: Steam only moves (and scrolls) between
// focusable items, so plain text below the last control could only be reached by
// touch.
function InfoRow(props: any, ...children: any[]) {
    return Row(h(Field, {
        focusable: true,
        childrenLayout: "below",
        childrenContainerWidth: "max",
        bottomSeparator: "none",
        ...props,
    }, ...children));
}

export function App() {
    const [s, setState] = useState(cachedState);
    const setS = useCallback((received: any) => {
        const next = withPendingPrefs(received, pendingPrefs);
        // When the backend measured elapsed, so the timer can run on between polls.
        next.received_at = Date.now();
        rememberState(next);
        notifyListIcon(next);
        setState(next);
    }, []);
    const [now, setNow] = useState(Date.now());
    const pinnedTop = useRef<any>(null);
    const tabRow = useRef<any>(null);
    // Where the top block rests below the scroller's top edge (under Decky's
    // title), measured once, before anything is pinned.
    const [pinOffset, setPinOffset] = useState<any>(null);
    // The tabs are pinned under the title while not recording (TabRow stickAt),
    // and stuck while they are there and not where they rest.
    const [tabsStuck, setTabsStuck] = useState(false);
    // How far below the top block the tabs rest (its margin), seen while not stuck.
    const tabsGap = useRef(0);
    const shown = shownTabs(!!s?.prefs.tools);
    const [tab, setTab] = useTab(shown);
    // Mount Again is running; the button stays off until it answers.
    const [remounting, setRemounting] = useState(false);
    const remount = () => {
        setRemounting(true);
        remountSaveFolder().then(setS).catch(() => {}).finally(() => setRemounting(false));
    };
    const capturing = !!(s && s.capturing);
    useEffect(() => {
        if (!capturing) return undefined;
        const timer = setInterval(() => setNow(Date.now()), TICK_MS);
        return () => clearInterval(timer);
    }, [capturing]);
    useEffect(() => {
        if (pinOffset !== null) return;
        const element = pinnedTop.current;
        const scroller = findScroller(element, true);
        if (!element || !scroller) return;
        const top = element.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
        setPinOffset(Math.max(Math.round(top), 0));
    });
    const tabsPinned = !capturing && pinOffset !== null;
    useEffect(() => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller) {
            setTabsStuck(false);
            return undefined;
        }
        // Stuck once they are up where they stay; where they rest they are lower.
        const check = () => {
            if (!tabRow.current || !pinnedTop.current) return;
            const top = tabRow.current.getBoundingClientRect().top;
            const stuck = top - scroller.getBoundingClientRect().top <= pinOffset + 1;
            if (!stuck) tabsGap.current = top - pinnedTop.current.getBoundingClientRect().bottom;
            setTabsStuck(stuck);
        };
        check();
        scroller.addEventListener("scroll", check, { passive: true });
        return () => scroller.removeEventListener("scroll", check);
    }, [tabsPinned, pinOffset]);
    // Where the panel is scrolled with the tabs just pinned: the start of their page under them.
    const tabsPinnedAt = (scroller: any) => Math.round(pinnedTop.current.getBoundingClientRect().bottom
        - scroller.getBoundingClientRect().top + scroller.scrollTop + tabsGap.current - pinOffset);
    const pinTabs = () => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!scroller || !pinnedTop.current) return;
        // Already there or further down: they show as they are.
        if (scroller.scrollTop >= tabsPinnedAt(scroller) - 1) return;
        scroller.scrollTo({ top: Math.min(tabsPinnedAt(scroller), scroller.scrollHeight - scroller.clientHeight), behavior: "smooth" });
    };
    // Another tab: its page from the start, under the tabs pinned. From further
    // down at once; from above, as focus on them scrolls, now that its page is
    // there: the last one may have been too short to reach (the Saved tab).
    const shownTab = useRef(tab);
    useLayoutEffect(() => {
        if (shownTab.current === tab) return;
        shownTab.current = tab;
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller || !pinnedTop.current) return;
        const at = tabsPinnedAt(scroller);
        if (scroller.scrollTop > at) scroller.scrollTop = at;
        else pinTabs();
    }, [tab]);
    // Rows Steam scrolls into view must not end up under what is pinned: the
    // scroller's scroll-padding-top keeps them below it.
    useEffect(() => {
        const element = pinnedTop.current;
        const scroller = findScroller(element, true);
        if (pinOffset === null || !scroller) return undefined;
        const saved = scroller.style.scrollPaddingTop;
        const pinned = capturing ? element.offsetHeight : pinOffset + (tabRow.current?.offsetHeight ?? 0);
        scroller.style.scrollPaddingTop = `${pinned}px`;
        return () => { scroller.style.scrollPaddingTop = saved; };
    }, [pinOffset, capturing, s?.error, tab]);

    const refresh = useCallback(() => getState().then((next: any) => {
        if (next.status !== "idle") watchRecording();
        setS(next);
    }).catch(() => {}), [setS]);
    useEffect(() => {
        refresh();
        const timer = setInterval(refresh, POLL_MS);
        return () => clearInterval(timer);
    }, [refresh]);

    // Note when the panel mounts or shows again, for the record button's guard.
    useEffect(() => {
        notePanelShown();
        const page = findSP?.()?.window?.document;
        if (!page) return undefined;
        const onVisibility = () => {
            if (page.visibilityState === "visible") notePanelShown();
        };
        page.addEventListener("visibilitychange", onVisibility);
        return () => page.removeEventListener("visibilitychange", onVisibility);
    }, []);

    // Built anew after a menu or modal: back to where the panel was scrolled,
    // before it is drawn (layout effects run before the focus effect below).
    useLayoutEffect(() => {
        const recent = menuOpenId && Date.now() - menuOpenedAt < MENU_RETURN_MS;
        const scroller = findScroller(panelTop);
        if (recent && scroller && menuScrollTop !== null) scroller.scrollTop = menuScrollTop;
    }, []);
    // Built anew after a menu or modal: hand focus back to what opened it.
    useEffect(() => {
        const id = menuOpenId;
        const recent = id && Date.now() - menuOpenedAt < MENU_RETURN_MS;
        forgetMenu();
        // Back from a menu or modal: the opener takes focus and is shown.
        return recent ? focusOnceShown(slotElements[id]) : resetPanelScroll();
    }, []);
    // The last drive went, and its remove button with the focus on it: to the save folder's.
    const drivesMounted = !!s?.drives_mounted;
    const hadDrives = useRef(false);
    useEffect(() => {
        if (hadDrives.current && !drivesMounted && tab === "saved" && !panelTop?.ownerDocument?.querySelector(".gpfocus")) {
            takeSteamFocus(slotElements.change ?? slotElements.recordings);
        }
        hadDrives.current = drivesMounted;
    }, [drivesMounted]);

    const choose = (call: (value: any) => Promise<any>, value: any) => call(value).then(setS).catch(() => {});

    if (!s) {
        return ScrollPanel(h(PanelSection, null, TopGroup(
            Row(h("div", { style: { ...CARD, background: "rgba(255, 255, 255, 0.06)" } },
                h("div", { style: { display: "flex", alignItems: "center", gap: "10px" } },
                    h("div", { style: { ...DOT, background: IDLE_COLOR } }),
                    h("div", { style: { fontWeight: "bold", color: "#d6dade" } }, t("status.loading"))))),
            // As the record button it stands for: no line under it.
            Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", disabled: true }, t("action.start"))),
        )));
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
    const changeCustomMbps = (value: number) => saveSlider("custom_mbps", setCustomMbps, value, s, setS);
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
    // Where the planes cannot be read all is composited: "auto" is "always" then, and
    // "off" records the display's settings throughout.
    const original = s.planes_usable ? s.prefs.original_colors
        : ({ auto: "always", off: "off.composited" } as any)[s.prefs.original_colors] || s.prefs.original_colors;
    // How the screen looks meanwhile (original_color_note), "plain" for no change.
    const screen = String(s.original_color).replace(".srgb", "").replace(/^hdr(?=$|\.)/, "pale");
    const originalNote = t(`original.note.${original}`)
        + (original === "always" && !["plain", "pale.plain"].includes(screen) ? `. ${t(`original.screen.${screen}`)}` : "");
    const changeHdrPeak = (value: number) => saveSlider("hdr_peak", setHdrPeak, value, s, setS);
    const toggle = () => {
        if (Date.now() - panelShownAt < RECORD_GUARD_MS) return undefined;
        // Before anything else: it answers the press.
        if (!recording && s.prefs.sounds) playRecordingSound("start");
        watchRecording();
        // The menu goes first, so the recording does not show it closing.
        if (!recording && s.prefs.close_on_start) Navigation?.CloseSideMenus?.();
        return (recording ? stopRecording() : startRecording()).then(setS).catch(() => {});
    };
    const accent = capturing ? RECORDING_COLOR : IDLE_COLOR;
    const transfer = transferLine(s.transfer);

    // The save folder's card or USB drive is out, or not mounted: what it holds is not known.
    const away = s.free_gb === null && s.output_removable;
    const folder = { name: t("folder"), side: away ? t("folder.unmounted") : s.free_gb !== null ? t("free", { gb: s.free_gb }) : "" };
    const [size, unit] = sizeLabel(s.recordings_bytes).split(" ");
    const recordings = away ? t("folder.unmounted") : s.recordings ? t("recordings.all", { count: s.recordings, size, unit }) : t("recordings.none");
    const folderFree = idle && !s.compare_step;

    const tabs: Record<string, () => any[]> = {
        display: () => [
            Row(h(Slot, { id: "method", menu: true }, h(DropdownItem, {
                label: t("method"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: ["kms", "pw"].map((data) => ({ data, label: t(`method.${data}`) })),
                selectedOption: method,
                onChange: (option: any) => choose(setMethod, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: !idle }, t(`method.${method}.note`))),
            // Hidden where the backend has nothing to change (unknown vibrancy range).
            method === "kms" && s.original_color ? Row(h(Slot, { id: "original", menu: true }, h(DropdownItem, {
                label: t("original.label"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: ["auto", "always", "off"].map((data) => ({ data, label: t(`original.${data}`) })),
                selectedOption: s.prefs.original_colors,
                onChange: (option: any) => choose(setOriginalColors, option.data),
            }))) : null,
            // An HDR output gamescope treats as narrow gamut: no setting gives the
            // original colors, so the warning comes first.
            hdrNarrow || hdrNarrowGame ? Row(h(Note, { color: hdrNarrow ? WARN_COLOR : undefined },
                t(hdrNarrow ? "original.warn.hdr_narrow" : "original.warn.hdr_narrow.game"))) : null,
            method === "kms" && s.original_color ? Row(h(OptionNote, { divider: !hdrNarrow, disabled: !idle },
                originalNote)) : null,
            hdrNarrow ? Row(h(Slot, { id: "openHdr" }, h(ButtonItem, {
                layout: "below",
                disabled: !idle,
                onClick: openHdrSettings,
            }, t("original.warn.open")))) : null,
            Row(h(Slot, { id: "quality", menu: true }, h(DropdownItem, {
                label: t("quality"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: qualityOptions,
                selectedOption: s.prefs.quality,
                onChange: (option: any) => choose(setQuality, option.data),
            }))),
            custom ? Row(h(Slot, { id: "customMbps" }, h(SliderField, {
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
            }))) : null,
            Row(h(OptionNote, { divider: true, disabled: !idle }, custom
                ? t("bitrate.custom.note", { rate: s.prefs.custom_mbps })
                : t("bitrate", { rate: mbps(s.preview_kbps["800"]), rate1080: mbps(s.preview_kbps["1080"]) }))),
            // As in Steam's own recording settings: the choices and what they are called.
            Row(h(Slot, { id: "maxHeight", menu: true }, h(DropdownItem, {
                label: t("height"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: s.max_heights.map((data: number) => ({ data, label: data ? t("height.pixels", { height: data }) : t("height.none") })),
                selectedOption: s.prefs.max_height,
                onChange: (option: any) => choose(setMaxHeight, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: !idle }, t("height.note"))),
            Row(h(Slot, { id: "fps", menu: true }, h(DropdownItem, {
                label: t("fps"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: [60, 30].map((data) => ({ data, label: `${data} FPS` })),
                selectedOption: s.prefs.fps,
                onChange: (option: any) => choose(setFps, option.data),
            }))),
            // No line at the end of the tab, where the HDR options are not.
            Row(h(OptionNote, { divider: showHdr, disabled: !idle }, t("fps.note"))),
            showHdr ? Row(h(Slot, { id: "hdrPeak" }, h(SliderField, {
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
            }))) : null,
            showHdr ? Row(h(OptionNote, { divider: true, disabled: !idle }, t("hdr.note"))) : null,
            showHdr ? Row(h(Slot, { id: "hdrPaperWhite" }, h(ToggleField, {
                label: t("hdr.white"),
                description: t(keepHighlights ? "hdr.white.300.note" : "hdr.white.203.note"),
                bottomSeparator: "none",
                disabled: !idle,
                checked: keepHighlights,
                onChange: (enabled: boolean) => choose(setHdrPaperWhite, enabled ? paperWhiteOn : paperWhiteOff),
            }))) : null,
        ],
        audio: () => [
            // Game sound and microphone alike.
            Row(h(Slot, { id: "audioCodec", menu: true }, h(DropdownItem, {
                label: t("audio.codec"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: s.audio_codecs.map((data: string) => ({ data, label: t(`audio.codec.${data}`) })),
                selectedOption: s.prefs.audio_codec,
                onChange: (option: any) => choose(setAudioCodec, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: !idle }, t(`audio.note.${s.prefs.audio_codec}`))),
            Row(h(Slot, { id: "audioKbps", menu: true }, h(DropdownItem, {
                label: t("audio.kbps"),
                bottomSeparator: "standard",
                disabled: !idle,
                rgOptions: s.audio_kbps_choices.map((data: number) => ({ data, label: `${data} kbps` })),
                selectedOption: s.prefs.audio_kbps,
                onChange: (option: any) => choose(setAudioKbps, option.data),
            }))),
            Row(h(Slot, { id: "mic" }, h(ToggleField, {
                label: t("mic"),
                bottomSeparator: "none",
                disabled: !idle,
                checked: s.prefs.mic,
                onChange: (enabled: boolean) => setMic(enabled).then(setS),
            }))),
            // Shown with the microphone off too, but then they do nothing.
            Row(h(Slot, { id: "micMono" }, h(ToggleField, {
                label: t("mic.mono"),
                description: t("mic.mono.note"),
                bottomSeparator: "none",
                disabled: !idle || !s.prefs.mic,
                checked: s.prefs.mic_mono,
                onChange: (enabled: boolean) => setMicMono(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "micMode" }, h(ToggleField, {
                label: t("mic.separate"),
                bottomSeparator: "none",
                disabled: !idle || !s.prefs.mic,
                checked: s.prefs.mic_mode === "separate",
                onChange: (enabled: boolean) => setMicMode(enabled ? "separate" : "mix").then(setS),
            }))),
            Row(h(OptionNote, { disabled: !idle || !s.prefs.mic }, t(`mic.note.${s.prefs.mic_mode}`))),
        ],
        options: () => [
            Row(h(Slot, { id: "closeOnStart" }, h(ToggleField, {
                label: t("close_on_start"),
                bottomSeparator: "standard",
                disabled: !idle,
                checked: !!s.prefs.close_on_start,
                onChange: (enabled: boolean) => setCloseOnStart(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "sounds" }, h(ToggleField, {
                label: t("sounds"),
                description: t("sounds.note"),
                bottomSeparator: "standard",
                disabled: !idle,
                checked: !!s.prefs.sounds,
                onChange: (enabled: boolean) => setSounds(enabled).then(setS),
            }))),
            // Hidden where the buttons cannot be read: not a Steam Deck.
            !s.buttons?.length ? null : Row(h(Slot, { id: "shortcut" }, h(ToggleField, {
                label: t("shortcut"),
                description: t("shortcut.note"),
                bottomSeparator: "none",
                disabled: !idle,
                checked: !!s.prefs.shortcut,
                onChange: (enabled: boolean) => setShortcut(enabled).then(setS),
            }))),
            // Also while it is off: the buttons can be chosen first.
            !s.buttons?.length ? null : Row(h(Slot, { id: "shortcutButtons", menu: true }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "standard",
                disabled: !idle,
                onClick: () => openShortcut(s, setS),
            }, shortcutGlyphs(s.prefs.shortcut_buttons)))),
            Row(h(Slot, { id: "tools" }, h(ToggleField, {
                label: t("tools"),
                description: t("tools.note"),
                bottomSeparator: "none",
                disabled: !idle,
                checked: !!s.prefs.tools,
                onChange: (enabled: boolean) => setTools(enabled).then(setS),
            }))),
        ],
        tools: () => [
            Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: showTestPattern }, t("pattern"))),
            Row(h(OptionNote, { divider: true }, t("pattern.note"))),
            Row(h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                disabled: !idle || !!s.compare_step,
                onClick: () => {
                    watchRecording();
                    // The menu goes first, as with the start button's option.
                    Navigation?.CloseSideMenus?.();
                    startComparison().then(setS).catch(() => {});
                },
            }, t("compare"))),
            Row(h(OptionNote, { divider: true, disabled: !idle || !!s.compare_step }, t("compare.note"))),
            Row(h(Slot, { id: "log", menu: true }, h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: openLog }, h(IconLabel, { icon: "log" }, t("log"))))),
            Row(h(OptionNote, null, t("log.note"))),
        ],
        saved: () => [
            // The newest recording in the save folder, also after a restart; opens the player on it.
            s.latest_file ? Row(h(Slot, { key: "last", id: "last" }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: () => openLastRecording(s.latest_file),
            }, h(DetailLabel, { icon: "last", name: t("last") }, recordingLabel({ name: basename(s.latest_file) }))))) : null,
            // A modal hides the menu and the panel is built anew; as a "menu" slot
            // the button gets focus back afterwards, like the dropdowns.
            Row(h(Slot, { key: "recordings", id: "recordings", menu: true }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: openRecordings,
            }, h(DetailLabel, { icon: "recordings", name: t("recordings") }, recordings)))),
            // While it cannot be changed a press does nothing; it looks the same, to be read.
            // The drive choice and the picker are modals too. Browsing can outlast
            // MENU_RETURN_MS, so the return is marked again when they close,
            // keeping the first scroll.
            typeof openFilePicker === "function" ? Row(h(Slot, { key: "change", id: "change", menu: folderFree }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: () => {
                    if (!folderFree) return;
                    pickFolder(s.output_dir)
                        .finally(() => {
                            if (menuOpenId !== "change") return;
                            restartMenuReturn();
                        })
                        .then((chosen) => (chosen ? setOutputDir(chosen).then(setS) : null))
                        .catch(() => {});
                },
            }, h(DetailLabel, { icon: "folder", ...folder }, s.output_dir)))) : InfoRow({ key: "folder" }, h(DetailLabel, folder, s.output_dir)),
            // FAT32 holds no file of 4 GiB: a long recording stops there.
            s.output_fat32 ? Row(h(Note, { key: "fat32", color: WARN_COLOR }, t("folder.fat32"))) : null,
            s.output_dir_custom ? Row(h(ButtonItem, {
                key: "default",
                layout: "below",
                bottomSeparator: "none",
                disabled: !idle || !!s.compare_step,
                onClick: () => setOutputDir("").then(setS).catch(() => {}),
            }, t("folder.default"))) : null,
            // Any card's or USB drive's, not only the save folder's.
            s.drives_mounted ? Row(h(Slot, { key: "eject", id: "eject", menu: folderFree && !s.transfer?.running }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                disabled: !folderFree || !!s.transfer?.running,
                // Writing what is left can outlast MENU_RETURN_MS, as browsing can above.
                onClick: () => openRemoveDrive(() => { if (menuOpenId === "eject") restartMenuReturn(); }),
            }, h(IconLabel, { icon: "eject" }, t("remove"))))) : null,
        ],
    };

    return ScrollPanel(
        // While recording, the status card and the stop button stay pinned at the
        // top of the panel; the rest scrolls under them.
        h("div", { ref: pinnedTop, style: capturing && pinOffset !== null ? pinnedTopStyle(pinOffset) : undefined },
            h(PanelSection, null, TopGroup(
            Row(h("div", { style: { ...CARD, background: capturing ? "rgba(255, 107, 107, 0.15)" : "rgba(255, 255, 255, 0.06)" } },
                h("div", { style: { display: "flex", alignItems: "center", gap: "10px" } },
                    h("div", { style: { ...DOT, background: accent } }),
                    h("div", null,
                        h("div", { style: { fontWeight: "bold", color: capturing ? "#ffffff" : "#d6dade" } },
                            t(capturing ? "status.recording.short" : `status.${s.status}`)),
                        capturing ? h(Note, null, t("active", { width: s.size[0], height: s.size[1], rate: mbps(s.kbps) })) : null,
                        capturing ? h(Note, null, `${s.fps} FPS ${s.hdr && s.hdr !== "external_sdr" ? "HDR → SDR" : "SDR"}`) : null,
                        // On its own line: appended above it wrapped next to the timer.
                        capturing && ["external", "external_sdr"].includes(s.hdr) ? h(Note, null, t(`hdr.${s.hdr}`)) : null,
                        s.compare_step ? h(Note, null, t("compare.step", {
                            index: s.compare_index, steps: s.compare_steps, method: t(`method.${s.compare_step}`),
                        })) : null,
                        // A copy or move runs beside a recording or on its own.
                        transfer ? h(Note, null, t(transfer.key, transfer.values)) : null)),
                capturing ? h("div", { style: { fontSize: "22px", fontWeight: "bold", fontVariantNumeric: "tabular-nums", color: RECORDING_COLOR } },
                    formatTime(Math.floor(elapsed))) : null)),
            Row(h(Slot, { id: "toggle" }, h(ButtonItem, { layout: "below", bottomSeparator: capturing ? "standard" : "none", disabled: (!idle && !recording) || (idle && !!s.compare_step), onClick: toggle },
                // None while it cannot be pressed.
                h(IconLabel, { icon: recording ? "stop" : idle && !s.compare_step ? "start" : "" }, t(capturing ? "action.stop" : "action.start"))))),
            s.error ? Row(h(Note, { color: s.error === "slept" ? WARN_COLOR : ERROR_COLOR }, t(`err.${s.error}`) + (s.error_detail ? ` (${s.error_detail})` : ""))) : null,
            DRIVE_ERRORS.includes(s.error) && idle && s.output_removable ? Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", disabled: remounting, onClick: remount }, t("remount"))) : null,
            s.error ? Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: () => clearError().then(setS) }, t("dismiss"))) : null,
            // 10-bit HDR input failed: recordings use NV12 until this retry. Under the
            // start button, where it is seen before recording; hidden while capturing.
            showRgb10Retry ? Row(h(Note, { color: ERROR_COLOR }, t("hdr.rgb10.failed"))) : null,
            showRgb10Retry ? Row(h(Slot, { id: "rgb10Retry" }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                description: t("hdr.rgb10.retry.note"),
                onClick: () => retryRgb10().then(setS).catch(() => {}),
            }, t("hdr.rgb10.retry")))) : null,
        ))),
        h(TabRow, { tabs: shown, tab, onTab: setTab, stickAt: tabsPinned ? pinOffset : null, stuck: tabsStuck, rowRef: tabRow, pin: pinTabs }),
        h(TabPage, { tab }, h(PanelSection, null, ScrollGroup(...tabs[tab]()))),
    );
}
