// Layer 7: the Quick Access panel.

import { ButtonItem, DropdownItem, Field, Navigation, PanelSection, PanelSectionRow, SliderField, ToggleField, findSP } from "@decky/ui";
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { openFilePicker } from "@decky/api";
import { clearError, getState, remountSaveFolder, retryRgb10, setCustomMbps, setFps, setHdrPaperWhite, setHdrPeak, setKmsOriginalColor, setMethod, setMic, setMicMode, setMicMono, setCloseOnStart, setOutputDir, setQuality, startComparison, startRecording, stopRecording } from "./backend";
import { MENU_RETURN_MS, RECORD_GUARD_MS, ScrollGroup, ScrollPanel, Slot, TopGroup, findScroller, focusOnceShown, forgetMenu, menuOpenId, menuOpenedAt, menuScrollTop, notePanelShown, panelShownAt, panelTop, pinnedTopStyle, resetPanelScroll, restartMenuReturn, slotElements } from "./focus";
import { basename, formatTime, mbps, transferLine, withPendingPrefs } from "./pure";
import { pickFolder } from "./player";
import { openLastRecording, openRecordings } from "./recordings";
import { CARD, DOT, ERROR_COLOR, FILE_NAME, IDLE_COLOR, NOTE, RECORDING_COLOR, WARN_COLOR, h, t } from "./shared";
import { openHdrSettings, steamHdrEnabled } from "./steam-internals";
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
// Decky's folder picker (FileSelectionType.FOLDER); missing on old Decky versions.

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

function Chevron({ up }: any) {
    return h("svg", { viewBox: "0 0 24 24", width: 18, height: 18, style: { display: "block" } },
        h("path", { d: up ? "M6 15l6-6 6 6" : "M6 9l6 6 6-6", fill: "none", stroke: "currentColor",
            strokeWidth: 2.5, strokeLinecap: "round", strokeLinejoin: "round" }));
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
function saveToolsOpen(open: boolean) {
    try {
        localStorage.setItem(TOOLS_OPEN_KEY, open ? "1" : "0");
    }
    catch {
        // Only a convenience; the section just opens folded next time.
    }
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
    // Where the top block rests below the scroller's top edge, measured unpinned.
    const [pinOffset, setPinOffset] = useState<any>(null);
    const [toolsOpen, setToolsOpen] = useState(loadToolsOpen);
    // Mount Again is running; the button stays off until it answers.
    const [remounting, setRemounting] = useState(false);
    const remount = () => {
        setRemounting(true);
        remountSaveFolder().then(setS).catch(() => {}).finally(() => setRemounting(false));
    };
    const toggleTools = useCallback(() => setToolsOpen((open: boolean) => {
        saveToolsOpen(!open);
        return !open;
    }), []);
    const capturing = !!(s && s.capturing);
    useEffect(() => {
        if (!capturing) return undefined;
        const timer = setInterval(() => setNow(Date.now()), TICK_MS);
        return () => clearInterval(timer);
    }, [capturing]);
    useEffect(() => {
        if (!capturing) {
            setPinOffset(null);
            return;
        }
        if (pinOffset !== null) return;
        const element = pinnedTop.current;
        const scroller = findScroller(element);
        if (!element || !scroller) return;
        const top = element.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
        setPinOffset(Math.max(Math.round(top), 0));
    }, [capturing, pinOffset]);
    // Rows Steam scrolls into view must not end up under the pinned top: the
    // scroller's scroll-padding-top keeps them below it.
    useEffect(() => {
        const element = pinnedTop.current;
        const scroller = findScroller(element);
        if (pinOffset === null || !scroller) return undefined;
        const saved = scroller.style.scrollPaddingTop;
        scroller.style.scrollPaddingTop = `${element.offsetHeight}px`;
        return () => { scroller.style.scrollPaddingTop = saved; };
    }, [pinOffset, s?.error]);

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

    const choose = (call: (value: any) => Promise<any>, value: any) => call(value).then(setS).catch(() => {});

    if (!s) {
        return ScrollPanel(h(PanelSection, null, TopGroup(
            Row(h("div", { style: { ...CARD, background: "rgba(255, 255, 255, 0.06)" } },
                h("div", { style: { display: "flex", alignItems: "center", gap: "10px" } },
                    h("div", { style: { ...DOT, background: IDLE_COLOR } }),
                    h("div", { style: { fontWeight: "bold", color: "#d6dade" } }, t("status.loading"))))),
            Row(h(ButtonItem, { layout: "below", disabled: true }, t("action.start"))),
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
    const changeHdrPeak = (value: number) => saveSlider("hdr_peak", setHdrPeak, value, s, setS);
    const toggle = () => {
        if (Date.now() - panelShownAt < RECORD_GUARD_MS) return undefined;
        watchRecording();
        // The menu goes first, so the recording does not show it closing.
        if (!recording && s.prefs.close_on_start) Navigation?.CloseSideMenus?.();
        return (recording ? stopRecording() : startRecording()).then(setS).catch(() => {});
    };
    const accent = capturing ? RECORDING_COLOR : IDLE_COLOR;
    const transfer = transferLine(s.transfer);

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
                        capturing && ["plain", "external", "external_sdr"].includes(s.hdr) ? h(Note, null, t(`hdr.${s.hdr}`)) : null,
                        s.compare_step ? h(Note, null, t("compare.step", {
                            index: s.compare_index, steps: s.compare_steps, method: t(`method.${s.compare_step}`),
                        })) : null,
                        // A copy or move runs beside a recording or on its own.
                        transfer ? h(Note, null, t(transfer.key, transfer.values)) : null)),
                capturing ? h("div", { style: { fontSize: "22px", fontWeight: "bold", fontVariantNumeric: "tabular-nums", color: RECORDING_COLOR } },
                    formatTime(Math.floor(elapsed))) : null)),
            // Idle, the option below closes the group with its line; while capturing
            // it is hidden, and the stop button takes the line.
            Row(h(Slot, { id: "toggle" }, h(ButtonItem, { layout: "below", bottomSeparator: capturing ? "standard" : "none", disabled: (!idle && !recording) || (idle && !!s.compare_step), onClick: toggle },
                t(capturing ? "action.stop" : "action.start")))),
            // Hidden while capturing, so the pinned top stays small.
            capturing ? null : Row(h(Slot, { id: "closeOnStart" }, h(ToggleField, {
                label: t("close_on_start"),
                bottomSeparator: "standard",
                disabled: !idle,
                checked: !!s.prefs.close_on_start,
                onChange: (enabled: boolean) => setCloseOnStart(enabled).then(setS),
            }))),
            s.error ? Row(h(Note, { color: ERROR_COLOR }, t(`err.${s.error}`) + (s.error_detail ? ` (${s.error_detail})` : ""))) : null,
            DRIVE_ERRORS.includes(s.error) && idle && s.output_removable ? Row(h(ButtonItem, { layout: "below", disabled: remounting, onClick: remount }, t("remount"))) : null,
            s.error ? Row(h(ButtonItem, { layout: "below", onClick: () => clearError().then(setS) }, t("dismiss"))) : null,
            // 10-bit HDR input failed: recordings use NV12 until this retry. Under the
            // start button, where it is seen before recording; hidden while capturing.
            showRgb10Retry ? Row(h(Note, { color: ERROR_COLOR }, t("hdr.rgb10.failed"))) : null,
            showRgb10Retry ? Row(h(Slot, { id: "rgb10Retry" }, h(ButtonItem, {
                layout: "below",
                description: t("hdr.rgb10.retry.note"),
                onClick: () => retryRgb10().then(setS).catch(() => {}),
            }, t("hdr.rgb10.retry")))) : null,
        ))),
        h(PanelSection, { title: t("section.settings") },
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
            method === "kms" && s.original_color ? Row(h(Slot, { id: "original" }, h(ToggleField, {
                label: t("original.label"),
                // An HDR output gamescope treats as narrow gamut: no setting gives the
                // original colors, on or off, so the warning comes first.
                description: hdrNarrow || hdrNarrowGame ? h("div", null,
                    h("div", { style: { color: hdrNarrow ? WARN_COLOR : undefined, marginBottom: "4px" } },
                        t(hdrNarrow ? "original.warn.hdr_narrow" : "original.warn.hdr_narrow.game")),
                    t(`original.note.${s.original_color}`)) : t(`original.note.${s.original_color}`),
                bottomSeparator: hdrNarrow ? "none" : "standard",
                disabled: !idle,
                checked: s.prefs.kms_original_color,
                onChange: (enabled: boolean) => setKmsOriginalColor(enabled).then(setS),
            }))) : null,
            hdrNarrow ? Row(h(Slot, { id: "openHdr" }, h(ButtonItem, {
                layout: "below",
                disabled: !idle,
                onClick: openHdrSettings,
            }, t("original.warn.open")))) : null,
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
                bottomSeparator: "standard",
                disabled: !idle,
                checked: keepHighlights,
                onChange: (enabled: boolean) => choose(setHdrPaperWhite, enabled ? paperWhiteOn : paperWhiteOff),
            }))) : null,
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
            Row(h(Slot, { id: "fps", menu: true }, h(DropdownItem, {
                label: t("fps"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: [60, 30].map((data) => ({ data, label: `${data} FPS` })),
                selectedOption: s.prefs.fps,
                onChange: (option: any) => choose(setFps, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: !idle }, t("fps.note"))),
            Row(h(Slot, { id: "mic" }, h(ToggleField, {
                label: t("mic"),
                // Mic off: this is the last setting, and its line sits above the tools button.
                // Mic on: its options follow as one group, without a line.
                bottomSeparator: s.prefs.mic ? "none" : "standard",
                disabled: !idle,
                checked: s.prefs.mic,
                onChange: (enabled: boolean) => setMic(enabled).then(setS),
            }))),
            s.prefs.mic ? Row(h(Slot, { id: "micMono" }, h(ToggleField, {
                label: t("mic.mono"),
                description: t("mic.mono.note"),
                bottomSeparator: "none",
                disabled: !idle,
                checked: s.prefs.mic_mono,
                onChange: (enabled: boolean) => setMicMono(enabled).then(setS),
            }))) : null,
            s.prefs.mic ? Row(h(Slot, { id: "micMode" }, h(ToggleField, {
                label: t("mic.separate"),
                bottomSeparator: "none",
                disabled: !idle,
                checked: s.prefs.mic_mode === "separate",
                onChange: (enabled: boolean) => setMicMode(enabled ? "separate" : "mix").then(setS),
            }))) : null,
            s.prefs.mic ? Row(h(OptionNote, { divider: true, disabled: !idle }, t(`mic.note.${s.prefs.mic_mode}`))) : null,
            // The tools stay in the settings section, with no section gap above them.
            // The button folds them away.
            // The line under the button only closes the folded section.
            Row(h(ButtonItem, { layout: "below", bottomSeparator: toolsOpen ? "none" : "standard", onClick: toggleTools },
                h("div", { style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "6px" } },
                    t("section.tools"), h(Chevron, { up: toolsOpen })))),
            toolsOpen ? h(Fragment, null,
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
                Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: showTestPattern }, t("pattern"))),
                Row(h(OptionNote, { divider: true }, t("pattern.note"))),
            ) : null,
        ),
        h(PanelSection, { title: t("section.saved") }, ScrollGroup(
            InfoRow({ key: "folder" },
                h(Note, null, s.output_dir),
                s.free_gb !== null ? h(Note, null, t("free", { gb: s.free_gb })) : null,
                // FAT32 holds no file of 4 GiB: a long recording stops there.
                s.output_fat32 ? h("div", { style: { ...NOTE, color: WARN_COLOR } }, t("folder.fat32")) : null),
            // The drive choice and the picker are modals too. Browsing can outlast
            // MENU_RETURN_MS, so the return is marked again when they close,
            // keeping the first scroll.
            typeof openFilePicker === "function" ? Row(h(Slot, { key: "change", id: "change", menu: true }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                disabled: !idle || !!s.compare_step,
                onClick: () => pickFolder(s.output_dir)
                    .finally(() => {
                        if (menuOpenId !== "change") return;
                        restartMenuReturn();
                    })
                    .then((folder) => (folder ? setOutputDir(folder).then(setS) : null))
                    .catch(() => {}),
            }, t("folder.change")))) : null,
            s.output_dir_custom ? Row(h(ButtonItem, {
                key: "default",
                layout: "below",
                bottomSeparator: "none",
                disabled: !idle || !!s.compare_step,
                onClick: () => setOutputDir("").then(setS).catch(() => {}),
            }, t("folder.default"))) : null,
            // Opens the player on this recording; A on a Field may also arrive as a
            // click, so the second call within a moment is dropped.
            // The newest recording in the save folder, also after a restart.
            s.latest_file ? Row(h(Slot, { key: "last", id: "last" }, h(Field, {
                focusable: true,
                childrenLayout: "below",
                childrenContainerWidth: "max",
                bottomSeparator: "none",
                onActivate: () => openLastRecording(s.latest_file),
                onClick: () => openLastRecording(s.latest_file),
            },
                h(Note, null, t("last")),
                h("div", { style: FILE_NAME }, basename(s.latest_file))))) : null,
            // A modal hides the menu and the panel is built anew; as a "menu" slot
            // the button gets focus back afterwards, like the dropdowns.
            Row(h(Slot, { key: "recordings", id: "recordings", menu: true }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: openRecordings,
            }, t("recordings")))),
        )),
    );
}
