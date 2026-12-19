// Layer 7: the Quick Access panel.

import { ButtonItem, DropdownItem, Field, Focusable, Navigation, PanelSection, PanelSectionRow, SliderField, ToggleField, findSP } from "@decky/ui";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { openFilePicker } from "@decky/api";
import { clearError, getState, remountSaveFolder, retryRgb10, setCustomMbps, setFps, setMaxHeight, setHdrPaperWhite, setHdrPeak, setOriginalColors, setMethod, setAudioCodec, setAudioKbps, setMic, setMicMode, setMicMono, setCloseOnStart, setShortcut, setSounds, setSavedToast, setTools, setOutputDir, setQuality, startComparison, startRecording, stopRecording } from "./backend";
import { MENU_RETURN_MS, MENU_SLOT, RECORD_GUARD_MS, ScrollGroup, ScrollPanel, Slot, TopGroup, findScroller, focusOnceShown, forgetMenu, menuOpenId, menuOpenedAt, menuScrollTop, notePanelShown, panelShownAt, panelTop, pinnedTopStyle, resetPanelScroll, restartMenuReturn, slotElements } from "./focus";
import { openLog } from "./log-view";
import { basename, cardFold, formatTime, mbps, pageRoom, recordingLabel, sizeLabel, tabsFold, transferLine, withPendingPrefs } from "./pure";
import { openRemoveDrive, pickFolder } from "./player";
import { openLastRecording, openRecordings } from "./recordings";
import { openShortcut, shortcutGlyphs } from "./shortcut";
import { CARD, Chevron, ERROR_COLOR, LineIcon, NOTE, RECORDING_COLOR, SOLID, WARN_COLOR, glyphText, h, shutter, t } from "./shared";
import { openHdrSettings, playRecordingSound, steamHdrEnabled, takeSteamFocus } from "./steam-internals";
import { TAB_FOLD_PX, TAB_GAP_FOLD_PX, TabPage, TabRow, foldTabs, shownTabs, useTab } from "./tabs";
import { showTestPattern } from "./test-pattern";
import { cachedState, notifyCapturing, rememberState, watchRecording } from "./watch";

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

// The status card is the record button too: the shutter while ready, the stop sign
// while recording. While starting, a press does nothing and the sign is faint: the
// shutter, then the stop sign once the video is written; saving, the stop sign.
// Between a comparison's recordings and loading, there is none. Focus lights its edge in the
// card's own tone, slowly fading and coming back, and leaves the colors inside, which
// a light button would turn dark.
// No lower than when ready, so it does not shrink as recording starts or stops:
// 2 + 10 + the title's 24 + the note's 16 + 10 + 2. The title's line is set, as
// on its own it was 24.7 px in Korean and 23.3 in English.
// Pinned at the top, it folds to one line as the panel scrolls: the sign and the
// title or the timer, 42 px (2 + 6 + the timer's 26 + 6 + 2), the notes going. The
// panel sets how far (--sr-card-fold, 0 to 1) and how tall it is then
// (--sr-card-height), as its notes are measured, and the room under it grows by as
// much (--sr-card-cut), so what is under it moves with the scrolling.
const RECORD_CARD_HEIGHT = 64;
const RECORD_CARD_FOLDED = 42;
// Under the card: a PanelSection's margin (24 px), less the tabs' own 12.
const CARD_ROOM = 24;
const TABS_GAP = 12;
const RECORD_CARD_STYLE = `.sr-record-card { border: 2px solid transparent; }
.sr-record-card.gpfocus { border-color: var(--sr-edge); animation: sr-record-card-breathe 1.8s ease-in-out infinite; }
@keyframes sr-record-card-breathe { 50% { border-color: var(--sr-edge-faint); } }
.sr-record-icon svg { width: calc(30px - 10px * var(--sr-card-fold, 0)); height: calc(30px - 10px * var(--sr-card-fold, 0)); }
.sr-record-notes { overflow: hidden; height: var(--sr-notes-height, auto); opacity: calc(1 - var(--sr-card-fold, 0)); }`;
// Steam's blue, faint, while a press would start and while starting; red while
// recording and saving, so starting or stopping changes the color once; grey while
// loading. Focus edges in the same tones, at full strength and at 30% between breaths.
const RECORD_CARD_TONES = {
    start: { background: "rgba(26, 159, 255, 0.14)", edge: "#66c0f4", faint: "rgba(102, 192, 244, 0.3)" },
    capturing: { background: "rgba(255, 107, 107, 0.15)", edge: "#ff8a8a", faint: "rgba(255, 138, 138, 0.3)" },
    other: { background: "rgba(255, 255, 255, 0.06)", edge: "#c7d5e0", faint: "rgba(199, 213, 224, 0.3)" },
};

function RecordCard({ action = "", icon = action, title, notes = [], timer = null, capturing = false, toneOf = "", onPress }: any) {
    const tone = RECORD_CARD_TONES[(toneOf || (capturing ? "capturing" : action === "start" ? "start" : "other")) as keyof typeof RECORD_CARD_TONES];
    return h(Focusable, {
        className: "sr-record-card",
        role: "button",
        "data-action": action,
        "aria-disabled": !action,
        noFocusRing: true,
        // Focusable even while a press does nothing: without anything to do on a
        // press Steam takes it for a mere box, and focus left on it as recording
        // started or stopped lost its light.
        focusable: true,
        onOKActionDescription: action ? t(`action.${action}`) : undefined,
        onActivate: () => { if (action) onPress(); },
        onClick: () => { if (action) onPress(); },
        style: {
            ...CARD, justifyContent: "flex-start", gap: "12px",
            padding: "calc(10px - 4px * var(--sr-card-fold, 0)) 14px",
            minHeight: `calc(${RECORD_CARD_HEIGHT}px - ${RECORD_CARD_HEIGHT - RECORD_CARD_FOLDED}px * var(--sr-card-fold, 0))`,
            height: "var(--sr-card-height, auto)",
            background: tone.background, "--sr-edge": tone.edge, "--sr-edge-faint": tone.faint,
        },
    }, h("style", null, RECORD_CARD_STYLE),
        icon ? h("div", { className: "sr-record-icon", style: { display: "flex", color: "#ffffff", opacity: action ? 1 : 0.4 } }, h(LineIcon, { shapes: BUTTON_ICONS[icon], size: 30 })) : null,
        // While recording the timer stands for the title, the card's color and sign
        // telling what it is: beside the notes it left them too narrow for 1920x1080.
        h("div", { style: { flex: 1, minWidth: 0 } },
            timer === null
                ? h("div", { className: "sr-record-title", style: { fontWeight: "bold", lineHeight: "24px", ...(action === "start" ? { fontSize: "16px" } : {}), color: action || capturing ? "#ffffff" : "#d6dade" } }, title)
                : h("div", { className: "sr-record-title", style: { fontSize: "22px", lineHeight: "26px", fontWeight: "bold", fontVariantNumeric: "tabular-nums", color: RECORDING_COLOR } }, timer),
            // Measured inside: the box's own height would stay on as its notes changed.
            h("div", { className: "sr-record-notes" }, h("div", null, ...notes))));
}

// Folds the pinned record card (in block) for the panel scrolled to scrollTop; the
// values go on the panel, for the card and the room under it.
export function foldRecordCard(block: any, scrollTop: number) {
    const card = block?.querySelector(".sr-record-card");
    if (!card || !block.parentElement) return;
    const title = card.querySelector(".sr-record-title")?.offsetHeight ?? 0;
    // Not the box's: folding it away, or notes that were there before, set that. Its
    // scrollHeight is no lower than it either.
    const notes = card.querySelector(".sr-record-notes")?.firstElementChild?.offsetHeight ?? 0;
    // CARD's padding and the border, around the sign or the lines, whichever is taller.
    const full = Math.max(RECORD_CARD_HEIGHT, 2 * (2 + 10) + Math.max(30, title + notes));
    const { fold, height } = cardFold(scrollTop, full, RECORD_CARD_FOLDED);
    const style = block.parentElement.style;
    style.setProperty("--sr-card-fold", String(fold));
    style.setProperty("--sr-card-height", `${height}px`);
    style.setProperty("--sr-card-cut", `${full - height}px`);
    style.setProperty("--sr-notes-height", `${notes * (1 - fold)}px`);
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

// A dropdown lower than Steam's (a 40 px button in a 60 px row), with the mark the
// lists of buttons have in place of Steam's triangle, which the style hides. Steam's
// own class names change, so the row and the button are found by where they are.
const MENU_BUTTON_HEIGHT = 32;
const MENU_ROW_HEIGHT = 48;
const MENU_ROW_PADDING = (MENU_ROW_HEIGHT - MENU_BUTTON_HEIGHT) / 2;
export const MENU_STYLE = `.${MENU_SLOT} > div { padding-top: ${MENU_ROW_PADDING}px !important; padding-bottom: ${MENU_ROW_PADDING}px !important; }
.${MENU_SLOT} [role="combobox"] { padding: ${(MENU_BUTTON_HEIGHT - 20) / 2}px 12px !important; }
.${MENU_SLOT} [role="combobox"] > div > svg { display: none; }`;

const menuValue = (value: any) => h("span", { style: { display: "flex", alignItems: "center", gap: "6px" } }, value, h(Chevron));

function MenuItem(props: any) {
    return h(DropdownItem, { ...props, renderButtonValue: menuValue });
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
        notifyCapturing(next);
        setState(next);
    }, []);
    const [now, setNow] = useState(Date.now());
    const pinnedTop = useRef<any>(null);
    const tabRow = useRef<any>(null);
    // Where the top block rests below the scroller's top edge (under Decky's
    // title), measured once, before anything is pinned.
    const [pinOffset, setPinOffset] = useState<any>(null);
    // The tabs are pinned under the record card folded (TabRow stickAt), and stuck
    // while they are there and not where they rest.
    const [tabsStuck, setTabsStuck] = useState(false);
    // The room under the pinned card, which grows as it folds: it ends at the same
    // place in the page whatever the fold.
    const cardRoom = useRef<any>(null);
    // How far below that room the tabs rest (the error under the card, and the
    // margins), seen while not stuck.
    const tabsGap = useRef(0);
    // Room under a page too short to fold the card, pin the tabs and fold their names
    // (--sr-page-room on the panel); and where the panel was last scrolled, which a
    // shorter page put in may have cut back before its room is there.
    const pageRoomNow = useRef(0);
    const scrolledTo = useRef(0);
    // The scroller's scroll-padding-top before the panel first set it, given back as
    // it goes: Decky's plugin list and other plugins' pages scroll in the same box.
    // Kept as the padding is first set (check), not as the scrolling is watched: that
    // runs after the panel has drawn, and so after the padding was set.
    const paddingBefore = useRef<string | null>(null);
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
    const tabsPinned = pinOffset !== null;
    // Where the tabs stay: under the card folded, as far below it as they rest.
    const tabsAt = (pinOffset ?? 0) + RECORD_CARD_FOLDED + TABS_GAP;
    // Rows Steam scrolls into view must not end up under what is pinned: the
    // scroller's scroll-padding-top keeps them below it.
    const check = useRef<any>(null);
    check.current = () => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller || !tabRow.current || !cardRoom.current) return;
        foldRecordCard(pinnedTop.current, scroller.scrollTop);
        // Stuck once they are up where they stay; where they rest they are lower.
        const top = tabRow.current.getBoundingClientRect().top;
        const stuck = top - scroller.getBoundingClientRect().top <= tabsAt + 1;
        if (!stuck) tabsGap.current = top - cardRoom.current.getBoundingClientRect().bottom;
        setTabsStuck(stuck);
        // Their names go as the panel scrolls on, and come back as it scrolls back,
        // the row going up to the card as they do; rows Steam scrolls to stay under
        // what is left of them.
        const fold = stuck ? tabsFold(scroller.scrollTop, tabsPinnedAt(scroller), TAB_FOLD_PX + TAB_GAP_FOLD_PX) : 0;
        foldTabs(tabRow.current, fold);
        if (paddingBefore.current === null) paddingBefore.current = scroller.style.scrollPaddingTop;
        scroller.style.scrollPaddingTop = `${tabsAt - TAB_GAP_FOLD_PX * fold + tabRow.current.offsetHeight}px`;
        const room = pageRoom(tabsPinnedAt(scroller) + TAB_FOLD_PX + TAB_GAP_FOLD_PX, scroller.scrollHeight, scroller.clientHeight, pageRoomNow.current);
        if (room !== pageRoomNow.current) {
            pageRoomNow.current = room;
            pinnedTop.current.parentElement?.style.setProperty("--sr-page-room", `${room}px`);
        }
    };
    useEffect(() => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller) {
            setTabsStuck(false);
            foldTabs(tabRow.current, 0);
            return undefined;
        }
        scrolledTo.current = scroller.scrollTop;
        const onScroll = () => {
            scrolledTo.current = scroller.scrollTop;
            check.current();
        };
        scroller.addEventListener("scroll", onScroll, { passive: true });
        return () => {
            scroller.removeEventListener("scroll", onScroll);
            if (paddingBefore.current !== null) scroller.style.scrollPaddingTop = paddingBefore.current;
            paddingBefore.current = null;
        };
    }, [tabsPinned]);
    // Drawn again: the card's notes and what is under it may have changed.
    useLayoutEffect(() => check.current());
    // Where the panel is scrolled with the tabs just pinned: the start of their page
    // under them. The room under the card ends at the same place in the page.
    const tabsPinnedAt = (scroller: any) => Math.round(cardRoom.current.getBoundingClientRect().bottom
        - scroller.getBoundingClientRect().top + scroller.scrollTop + tabsGap.current - tabsAt);
    // unfold: for focus on the tabs, from further down too, back to where their names
    // show (it comes up from the page's first row, a few dozen px). A touch leaves them.
    const pinTabs = (unfold = false) => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!scroller || !cardRoom.current) return;
        // Already there or further down, or as far as a short page goes: they show as
        // they are. Steam's smooth scroll there would go on after a touch has put
        // another tab's longer page in, back down to where the short one ends.
        const top = Math.min(tabsPinnedAt(scroller), scroller.scrollHeight - scroller.clientHeight);
        if (unfold ? Math.abs(scroller.scrollTop - top) <= 1 : scroller.scrollTop >= top - 1) return;
        scroller.scrollTo({ top, behavior: "smooth" });
    };
    // Another tab: its page from the start, under the tabs pinned. From further
    // down at once; from above, as focus on them scrolls, now that its page is
    // there: the last one may have been too short to reach (the Saved tab).
    const shownTab = useRef(tab);
    useLayoutEffect(() => {
        if (shownTab.current === tab) return;
        shownTab.current = tab;
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller || !cardRoom.current) return;
        // From where it was before the new page came in: a shorter one has cut the
        // scrolling back by now, and has its room only now (check, above).
        const at = tabsPinnedAt(scroller);
        if (scrolledTo.current >= at - 1) {
            // Through Steam's scrollTo, not smooth: that ends the smooth scroll the new
            // tab's focus began as it unfolded them (L1 and R1 focus it first).
            scroller.scrollTo({ top: at, behavior: "instant" });
            check.current();
        }
        else pinTabs();
    }, [tab]);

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
        return ScrollPanel(h(PanelSection, null, TopGroup(Row(h(RecordCard, { title: t("status.loading") })))));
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
    const transfer = transferLine(s.transfer);

    // The save folder's card or USB drive is out, or not mounted: what it holds is not known.
    const away = s.free_gb === null && s.output_removable;
    const folder = { name: t("folder"), side: away ? t("folder.unmounted") : s.free_gb !== null ? t("free", { gb: s.free_gb }) : "" };
    const [size, unit] = sizeLabel(s.recordings_bytes).split(" ");
    const recordings = away ? t("folder.unmounted") : s.recordings ? t("recordings.all", { count: s.recordings, size, unit }) : t("recordings.none");
    const folderFree = idle && !s.compare_step;

    const tabs: Record<string, () => any[]> = {
        display: () => [
            Row(h(Slot, { id: "method", menu: true }, h(MenuItem, {
                label: t("method"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: ["kms", "pw"].map((data) => ({ data, label: t(`method.${data}`) })),
                selectedOption: method,
                onChange: (option: any) => choose(setMethod, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: !idle }, t(`method.${method}.note`))),
            // Hidden where the backend has nothing to change (unknown vibrancy range).
            method === "kms" && s.original_color ? Row(h(Slot, { id: "original", menu: true }, h(MenuItem, {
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
            Row(h(Slot, { id: "quality", menu: true }, h(MenuItem, {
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
            Row(h(Slot, { id: "maxHeight", menu: true }, h(MenuItem, {
                label: t("height"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: s.max_heights.map((data: number) => ({ data, label: data ? t("height.pixels", { height: data }) : t("height.none") })),
                selectedOption: s.prefs.max_height,
                onChange: (option: any) => choose(setMaxHeight, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: !idle }, t("height.note"))),
            Row(h(Slot, { id: "fps", menu: true }, h(MenuItem, {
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
            Row(h(Slot, { id: "audioCodec", menu: true }, h(MenuItem, {
                label: t("audio.codec"),
                bottomSeparator: "none",
                disabled: !idle,
                rgOptions: s.audio_codecs.map((data: string) => ({ data, label: t(`audio.codec.${data}`) })),
                selectedOption: s.prefs.audio_codec,
                onChange: (option: any) => choose(setAudioCodec, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: !idle }, t(`audio.note.${s.prefs.audio_codec}`))),
            Row(h(Slot, { id: "audioKbps", menu: true }, h(MenuItem, {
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
            Row(h(Slot, { id: "savedToast" }, h(ToggleField, {
                label: t("saved_toast"),
                description: t("saved_toast.note"),
                bottomSeparator: "standard",
                disabled: !idle,
                checked: s.prefs.saved_toast !== false,
                onChange: (enabled: boolean) => setSavedToast(enabled).then(setS),
            }))),
            // Hidden where the buttons cannot be read: not a Steam Deck.
            !s.buttons?.length ? null : Row(h(Slot, { id: "shortcut" }, h(ToggleField, {
                label: t("shortcut"),
                description: glyphText(t("shortcut.note")),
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
        // The record card stays pinned at the top of the panel, folding as the rest
        // scrolls under it. A PanelSection's padding, not one: its margin would leave
        // the pinned block, under what the panel sets for the card's fold.
        h("div", { ref: pinnedTop, style: pinOffset !== null ? pinnedTopStyle(pinOffset) : undefined },
            h("div", { style: { padding: "0 16px" } }, TopGroup(
            Row(h(Slot, { id: "toggle" }, h(RecordCard, {
                action: recording ? "stop" : idle && !s.compare_step ? "start" : "",
                icon: recording || (capturing && s.status === "starting") || s.status === "saving" ? "stop" : (idle && !s.compare_step) || s.status === "starting" ? "start" : "",
                // Ready, it says what a press does, and how it would record.
                title: idle && !s.compare_step ? t("action.start") : capturing ? null : t(`status.${s.status}`),
                notes: [
                    idle && !s.compare_step ? h(Note, { key: "ready" }, `${t("status.idle")} · ${t(`method.${method}`)} · ${s.prefs.fps} FPS`) : null,
                    capturing ? h(Note, { key: "size" }, t("active", { width: s.size[0], height: s.size[1], rate: mbps(s.kbps) })) : null,
                    capturing ? h(Note, { key: "fps" }, `${s.fps} FPS ${s.hdr && s.hdr !== "external_sdr" ? "HDR → SDR" : "SDR"}`) : null,
                    // On its own line: appended above it wrapped.
                    capturing && ["external", "external_sdr"].includes(s.hdr) ? h(Note, { key: "hdr" }, t(`hdr.${s.hdr}`)) : null,
                    s.compare_step ? h(Note, { key: "compare" }, t("compare.step", {
                        index: s.compare_index, steps: s.compare_steps, method: t(`method.${s.compare_step}`),
                    })) : null,
                    // A copy or move runs beside a recording or on its own.
                    transfer ? h(Note, { key: "transfer" }, t(transfer.key, transfer.values)) : null,
                ],
                timer: capturing ? formatTime(Math.floor(elapsed)) : null,
                capturing,
                toneOf: capturing || s.status === "saving" ? "capturing" : idle || s.status === "starting" ? "start" : "",
                onPress: toggle,
            })))))),
        // A PanelSection's margin under the card, and as much again as it has folded.
        h("div", { ref: cardRoom, className: "sr-card-room", style: { height: `calc(${CARD_ROOM}px + var(--sr-card-cut, 0px))` } }),
        // Not pinned: an error with its buttons took much of the panel. Up into the room
        // above, as close to the card as they were in its section.
        s.error || showRgb10Retry ? h("div", { style: { marginTop: `${-CARD_ROOM}px` } }, h(PanelSection, null, ScrollGroup(
            // Apart from the card above it as the card is from the title.
            s.error ? Row(h("div", { className: "sr-error", style: { paddingTop: "8px" } },
                h(Note, { color: s.error === "slept" ? WARN_COLOR : ERROR_COLOR }, t(`err.${s.error}`) + (s.error_detail ? ` (${s.error_detail})` : "")))) : null,
            DRIVE_ERRORS.includes(s.error) && idle && s.output_removable ? Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", disabled: remounting, onClick: remount }, t("remount"))) : null,
            s.error ? Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: () => clearError().then(setS) }, t("dismiss"))) : null,
            // 10-bit HDR input failed: recordings use NV12 until this retry. Under the
            // record card, where it is seen before recording; hidden while capturing.
            showRgb10Retry ? Row(h(Note, { color: ERROR_COLOR }, t("hdr.rgb10.failed"))) : null,
            showRgb10Retry ? Row(h(Slot, { id: "rgb10Retry" }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                description: t("hdr.rgb10.retry.note"),
                onClick: () => retryRgb10().then(setS).catch(() => {}),
            }, t("hdr.rgb10.retry")))) : null,
        ))) : null,
        h(TabRow, { tabs: shown, tab, onTab: setTab, stickAt: tabsPinned ? tabsAt : null, stuck: tabsStuck, cover: TABS_GAP, rowRef: tabRow, pin: () => pinTabs(true) }),
        // A row touched shows the tabs pinned over its page, as a row reached from them does.
        h(TabPage, { tab, onTap: tabsPinned ? () => pinTabs() : undefined }, h("style", null, MENU_STYLE), h(PanelSection, null, ScrollGroup(...tabs[tab]()))),
        // Empty but on short pages: the Saved tab's.
        h("div", { className: "sr-page-room", style: { height: "var(--sr-page-room, 0px)" } }),
    );
}
