// Layer 7: the Quick Access panel.

import { ButtonItem, DropdownItem, Field, Focusable, Navigation, PanelSection, PanelSectionRow, SliderField, ToggleField, findSP } from "@decky/ui";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { openFilePicker } from "@decky/api";
import { checkUpdate, clearError, getState, remountSaveFolder, screenshotFolderProblem, setCustomMbps, setFps, setMaxHeight, setHdrGames, setHdrPaperWhite, setHdrPeak, setHdrScreenshots, setHdrScreenshotsKeep, setOriginalColors, setMethod, setAudioCodec, setAudioKbps, setMic, setMicMode, setMicMono, setCloseOnStart, setShortcut, setSound, setSavedToast, setReplay, setReplayAchievements, setReplayGameOnly, setReplaySeconds, setReplayShortcut, setReplayStore, setTools, setUpdateCheck, setUpdatePrereleases, setOutputDir, setQuality, setVideoCodec, startRecording, stopRecording } from "./backend";
import { MENU_RETURN_MS, MENU_SLOT, RECORD_GUARD_MS, ScrollGroup, ScrollPanel, Slot, TopGroup, findScroller, focusOnceShown, forgetMenu, menuOpenId, menuOpenedAt, menuScrollTop, notePanelShown, panelShownAt, panelTop, pinnedTopStyle, resetPanelScroll, restartMenuReturn, slotElements } from "./focus";
import { openLog } from "./log-view";
import { SAVED_NOTES, basename, cardFold, formatTime, mbps, pageRoom, sizeLabel, tabsFold, transferLine, withPendingPrefs } from "./pure";
import { openRemoveDrive, pickFolder } from "./player";
import { openLastRecording, openRecordings } from "./recordings";
import { LengthMarks, ReplaySaveButton, StoreNote, StoreSlider } from "./replay";
import { openShortcut, shortcutGlyphs } from "./shortcut";
import { CARD, Chevron, DottedIcon, ERROR_COLOR, LineIcon, NEW_COLOR, NOTE, RECORDING_COLOR, SOLID, WARN_COLOR, glyphText, h, recordingName, replayLength, shutter, t } from "./shared";
import { achievementsHeard, canSetSteamSettings, playRecordingSound, screenshotsHeard, setSteamSetting, steamHdrEnabled, steamScreenshots, takeSteamFocus } from "./steam-internals";
import { TAB_FOLD_PX, TAB_GAP_FOLD_PX, TabPage, TabRow, foldTabs, useTab } from "./tabs";
import { showTestPattern } from "./test-pattern";
import { UpdateCard, updateLine } from "./update";
import { askReplay, busy, cachedState, notifyHeader, rememberState, watchRecording } from "./watch";

// A slider moves at once; the backend hears the value once it stops moving.
// Until the backend has stored it, states from polls (or from saving an earlier
// value) still carry the old number and would make the slider jump back, so the
// value being set wins over theirs. One entry per slider, by pref name.
const SLIDER_SAVE_MS = 300;
const sliderTimers: Record<string, any> = {};
const pendingPrefs: Record<string, any> = {};

function saveSlider(key: string, save: (value: any) => Promise<any>, value: number | string, current: any, setS: (state: any, at?: number) => void) {
    pendingPrefs[key] = value;
    setS(current, current.received_at);
    clearTimeout(sliderTimers[key]);
    sliderTimers[key] = setTimeout(() => save(value).then((saved: any) => {
        // No newer value since: the backend's is right again, also where it kept another (the
        // peak's top follows the display, and what is being recorded changes nothing).
        if (pendingPrefs[key] === value) delete pendingPrefs[key];
        setS(saved);
    }).catch(() => {
        delete pendingPrefs[key];
    }), SLIDER_SAVE_MS);
}

// Whether the options for screenshots are unfolded, across the panel's rebuilds and
// sessions, as the tab last shown is (tabs.ts).
const SHOTS_KEY = "screen-recorder.screenshots";
const shotsWereOpen = () => {
    try {
        return localStorage.getItem(SHOTS_KEY) === "open";
    }
    catch {
        return false;
    }
};
// main.py's HDR_SCREENSHOTS.
const HDR_SCREENSHOTS = ["gamescope", "plugin", "avif"];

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

// first: at the top of a tab, as far from the tabs, 4 px over the page, as from its line.
function OptionNote({ divider, disabled, first, children }: any) {
    return h("div", { style: {
        ...NOTE,
        ...(disabled ? { color: DISABLED_NOTE_COLOR } : {}),
        ...(first ? { paddingTop: "8px" } : {}),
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
    tools: [["path", { d: "M20.5 7.5a5.2 5.2 0 0 1-6.8 5.9L7 20.1a2.2 2.2 0 0 1-3.1-3.1l6.7-6.7a5.2 5.2 0 0 1 5.9-6.8l-2.9 2.9.6 3.4 3.4.6z" }]],
    mic: [["rect", { x: 8.5, y: 2.5, width: 7, height: 12, rx: 3.5 }], ["path", { d: "M5 11.5a7 7 0 0 0 14 0M12 18.5v3M8.5 21.5h7" }]],
    lock: [["rect", { x: 4.5, y: 10.5, width: 15, height: 11, rx: 2 }], ["path", { d: "M8 10.5V7a4 4 0 0 1 8 0v3.5" }]],
    update: [["path", { d: "M20.5 12a8.5 8.5 0 1 1-2.6-6.1L20.5 8.4M20.5 3.2v5.2h-5.2" }]],
    shots: [["path", { d: "M4.5 7h3l1.8-2.8h5.4L16.5 7h3a2 2 0 0 1 2 2v9.5a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2z" }], ["circle", { cx: 12, cy: 13.3, r: 3.7 }]],
    log: [["path", { d: "M14 2.5H6.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8z" }], ["path", { d: "M14 2.5V8h5.5M8.5 12.5h7M8.5 16.5h5" }]],
};

// news: what is new behind the button, which has a dot then.
const buttonIcon = (icon: string, news = "") => (news ? h(DottedIcon, { shapes: BUTTON_ICONS[icon], label: news }) : h(LineIcon, { shapes: BUTTON_ICONS[icon] }));

function IconLabel({ icon, news = "", children }: any) {
    return h("div", { style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "9px" } },
        icon ? buttonIcon(icon, news) : null, h("span", null, children));
}

// The status card is the record button too: the shutter while ready, the stop sign
// while recording. While starting, a press does nothing and the sign is faint: the
// shutter, then the stop sign once the video is written; saving, the stop sign.
// Loading, there is none. Focus lights its edge in the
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
.sr-record-notes { overflow: hidden; height: var(--sr-notes-height, auto); opacity: calc(1 - var(--sr-card-fold, 0)); }
.sr-record-mic { display: flex; color: ${NOTE.color}; opacity: var(--sr-card-fold, 0); }`;
// Steam's blue, faint, while a press would start and while starting; red while
// recording and saving, so starting or stopping changes the color once; grey while
// loading. Focus edges in the same tones, at full strength and at 30% between breaths.
const RECORD_CARD_TONES = {
    start: { background: "rgba(26, 159, 255, 0.14)", edge: "#66c0f4", faint: "rgba(102, 192, 244, 0.3)" },
    capturing: { background: "rgba(255, 107, 107, 0.15)", edge: "#ff8a8a", faint: "rgba(255, 138, 138, 0.3)" },
    other: { background: "rgba(255, 255, 255, 0.06)", edge: "#c7d5e0", faint: "rgba(199, 213, 224, 0.3)" },
};

// The title or the timer, with the microphone's sign after it, which comes as the notes
// go with theirs (withMic). Never on a second line: beside the replay's button there is
// just room for "Start Recording" and it, folded; before that it is not seen.
const TITLE_LINE = { display: "flex", alignItems: "center", gap: "5px", whiteSpace: "nowrap" };
const micSign = () => h(LineIcon, { shapes: BUTTON_ICONS.mic, size: 13 });

// narrow: the replay's button is beside it. mic: the microphone is recorded too.
function RecordCard({ action = "", icon = action, title, notes = [], timer = null, capturing = false, toneOf = "", narrow = false, mic = false, onPress }: any) {
    const foldedMic = mic ? h("div", { className: "sr-record-mic", "aria-hidden": true }, micSign()) : null;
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
            ...CARD, justifyContent: "flex-start", gap: narrow ? "9px" : "12px",
            padding: `calc(10px - 4px * var(--sr-card-fold, 0)) ${narrow ? "8px" : "14px"} calc(10px - 4px * var(--sr-card-fold, 0)) ${narrow ? "12px" : "14px"}`,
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
                ? h("div", { className: "sr-record-title", style: { ...TITLE_LINE, fontWeight: "bold", lineHeight: "24px", ...(action === "start" ? { fontSize: "16px" } : {}), color: action || capturing ? "#ffffff" : "#d6dade" } }, title, foldedMic)
                : h("div", { className: "sr-record-title", style: { ...TITLE_LINE, fontSize: "22px", lineHeight: "26px", fontWeight: "bold", fontVariantNumeric: "tabular-nums", color: RECORDING_COLOR } }, timer, foldedMic),
            // Measured inside: the box's own height would stay on as its notes changed.
            h("div", { className: "sr-record-notes" }, h("div", null, ...notes))));
}

// The end of the card's lines on what is recorded: the microphone's sign where it is too.
const withMic = (mic: boolean, line: string) => (mic
    ? h("div", { style: { display: "flex", alignItems: "center", gap: "5px" } }, line,
        h("div", { role: "img", "aria-label": t("mic"), style: { display: "flex" } }, micSign()))
    : line);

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

// From the start of the tabs' page, in px, where a row put in over what is shown (why it
// cannot be changed) is to push it down, not to scroll the panel on.
const PAGE_START = 80;

// How long after the menu opens a scroll is Steam's, of the row that had the focus.
const OPENING_MS = 1000;
// And how long a smooth scroll takes at most (Steam's: 200 ms).
const SMOOTH_MS = 500;

// Gives the page the room it needs to scroll as far as `needed` (pageRoom), in place of
// the room it has; what that is now. A page shorter than the scroller, as with a small
// interface scale, does not show in scrollHeight, which is no less than clientHeight:
// it is measured with room to spare, which is gone again before anything is drawn.
export function givePageRoom(panel: any, scroller: any, needed: number, room: number): number {
    const give = (px: number) => { panel?.style.setProperty("--sr-page-room", `${px}px`); };
    let given = room;
    if (scroller.scrollHeight <= scroller.clientHeight) give(given += scroller.clientHeight);
    const now = pageRoom(needed, scroller.scrollHeight, scroller.clientHeight, given);
    if (now !== given) give(now);
    return now;
}

// A button that also tells what it is about, under its name. Fainter by opacity: a
// focused button is light, its text dark. Into the button's wide sides, for long paths;
// without an icon it stands by itself, not on a button.
const DETAIL = { fontSize: "12px", lineHeight: "16px", opacity: 0.7 };

// open: for a button that unfolds what is under it, whether it has (the bar MENU_STYLE
// draws at its left then).
function DetailLabel({ icon, news = "", name, side, open, children }: any) {
    return h("div", { className: open ? "sr-unfolded" : undefined, style: { display: "flex", alignItems: "center", gap: "10px", margin: icon ? "0 -10px" : 0, textAlign: "left" } },
        icon ? buttonIcon(icon, news) : null,
        h("div", { style: { flex: 1, minWidth: 0 } },
            h("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "14px", lineHeight: "20px" } },
                h("span", null, name), side ? h("span", { style: { ...DETAIL, whiteSpace: "nowrap" } }, side) : null),
            h("div", { style: { ...DETAIL, overflowWrap: "anywhere" } }, children)),
        open === undefined ? null : h("div", { style: { display: "flex", transform: open ? "rotate(180deg)" : "none", transition: "transform 0.2s" } }, h(Chevron)));
}

// A dropdown lower than Steam's (a 40 px button in a 60 px row), with the mark the
// lists of buttons have in place of Steam's triangle, which the style hides. Steam's
// own class names change, so the row and the button are found by where they are.
// Steam also keeps the button to half the row, where the mark of a longer choice is cut off.
const MENU_BUTTON_HEIGHT = 32;
const MENU_ROW_HEIGHT = 48;
const MENU_ROW_PADDING = (MENU_ROW_HEIGHT - MENU_BUTTON_HEIGHT) / 2;
export const MENU_STYLE = `.${MENU_SLOT} > div { padding-top: ${MENU_ROW_PADDING}px !important; padding-bottom: ${MENU_ROW_PADDING}px !important; }
.${MENU_SLOT} > div > :has([role="combobox"]) { max-width: none !important; }
.${MENU_SLOT} [role="combobox"] { padding: ${(MENU_BUTTON_HEIGHT - 20) / 2}px 12px !important; }
.${MENU_SLOT} [role="combobox"] > div > svg { display: none; }
button:has(> .sr-unfolded):not(.gpfocus):not(:hover) { background-image: linear-gradient(#1a9fff, #1a9fff) !important; background-size: 3px 100% !important; background-repeat: no-repeat !important; }`;

const menuValue = (value: any) => h("span", { style: { display: "flex", alignItems: "center", gap: "6px" } }, value, h(Chevron));

// The default choice is marked in the list that opens, and not on the button,
// which draws the chosen one's own name. The mark's space does not break
// (menu.default): the list's items are flex boxes, which dropped a plain one.
// defaultLabel: what marks it, where that says more than the default (menu.default.*).
export function MenuItem({ defaultOption, defaultLabel = "menu.default", ...props }: any) {
    const options = props.rgOptions.map((option: any) => option.data === defaultOption
        ? { ...option, label: t(defaultLabel, { label: option.label }) } : option);
    const chosen = props.rgOptions.find((option: any) => option.data === props.selectedOption);
    return h(DropdownItem, {
        ...props,
        rgOptions: options,
        renderButtonValue: (value: any) => menuValue(chosen ? chosen.label : value),
    });
}

const SOUNDS = ["start", "stop", "replay"];
const SPEAKER = ["path", { d: "M3.5 9.5h3.5L11.5 5.5v13l-4.5-4H3.5z" }];
const SOUND_ON = [SPEAKER, ["path", { d: "M15.5 9a4.2 4.2 0 0 1 0 6M18.5 6a8.5 8.5 0 0 1 0 12" }]];
const SOUND_OFF = [SPEAKER, ["path", { d: "M16 9.5l5 5M21 9.5l-5 5" }]];
const SOUND_STYLE = `.sr-sound { flex: 1 1 0; min-width: 0; height: ${MENU_BUTTON_HEIGHT}px; display: flex; align-items: center; justify-content: center; gap: 5px; font-size: 14px; line-height: 20px; white-space: nowrap; border-radius: 2px; background: rgba(255, 255, 255, 0.06); color: #8b929a; }
.sr-sound[aria-checked="true"] { background: rgba(26, 159, 255, 0.28); color: #ffffff; }
.sr-sound.gpfocus { background: #ffffff; color: #0e141b; }`;

// A button for each of Steam's recording sounds, on or off, side by side.
export function SoundButtons({ sounds, onChange }: any) {
    return h(Field, { label: t("sounds"), description: t("sounds.note"), childrenLayout: "below", childrenContainerWidth: "max", bottomSeparator: "standard" },
        h("style", null, SOUND_STYLE),
        h(Focusable, { "flow-children": "row", style: { display: "flex", gap: "6px" } }, SOUNDS.map((sound) => {
            const on = !!sounds[sound];
            const press = () => onChange(sound, !on);
            return h(Focusable, {
                key: sound, className: "sr-sound", role: "switch", "aria-checked": on,
                noFocusRing: true, focusable: true, onActivate: press, onClick: press,
                // Pressed anywhere, a Field gives the focus to the one in it that had it
                // last, and keeps the browser from giving it to the one touched.
                onMouseDown: (event: any) => event.stopPropagation(),
            }, h(LineIcon, { shapes: on ? SOUND_ON : SOUND_OFF, size: 15 }), t(`sounds.${sound}`));
        })));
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
    const setS = useCallback((received: any, at = Date.now()) => {
        const next = withPendingPrefs(received, pendingPrefs);
        // When the backend measured elapsed, so the timer can run on between polls.
        next.received_at = at;
        rememberState(next);
        notifyHeader(next);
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
    // margins), seen while not stuck; null until it has been.
    const tabsGap = useRef<number | null>(null);
    // Room under a page too short to fold the card, pin the tabs and fold their names
    // (--sr-page-room on the panel); and where the panel was last scrolled, which a
    // shorter page put in may have cut back before its room is there.
    const pageRoomNow = useRef(0);
    const scrolledTo = useRef(0);
    // Where the room under the card ended in the page, which is as low as the card is tall.
    const cardEnd = useRef<number | null>(null);
    // When the smooth scroll to where the tabs pin began (pinTabs).
    const pinningSince = useRef(0);
    // The scroller's scroll-padding-top before the panel first set it, given back as
    // it goes: Decky's plugin list and other plugins' pages scroll in the same box.
    // Kept as the padding is first set (check), not as the scrolling is watched: that
    // runs after the panel has drawn, and so after the padding was set.
    const paddingBefore = useRef<string | null>(null);
    const [tab, setTab] = useTab();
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
    // Behind another of the menu's side tabs the panel goes on, and may be built, without a
    // layout: everything is at 0 there, and nothing is to be measured.
    const laidOut = () => !!pinnedTop.current?.offsetHeight;
    const measurePin = () => {
        const element = pinnedTop.current;
        const scroller = findScroller(element, true);
        if (pinOffset !== null || !scroller || !laidOut()) return;
        const top = element.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
        setPinOffset(Math.max(Math.round(top), 0));
    };
    useEffect(measurePin);
    const tabsPinned = pinOffset !== null;
    // Where the tabs stay: under the card folded, as far below it as they rest.
    const tabsAt = (pinOffset ?? 0) + RECORD_CARD_FOLDED + TABS_GAP;
    // Rows Steam scrolls into view must not end up under what is pinned: the
    // scroller's scroll-padding-top keeps them below it.
    const check = useRef<any>(null);
    check.current = () => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller || !tabRow.current || !cardRoom.current || !laidOut()) return;
        foldRecordCard(pinnedTop.current, scroller.scrollTop);
        // Stuck once they are up where they stay; where they rest they are lower.
        const top = tabRow.current.getBoundingClientRect().top;
        const stuck = top - scroller.getBoundingClientRect().top <= tabsAt + 1;
        if (!stuck) tabsGap.current = top - cardRoom.current.getBoundingClientRect().bottom;
        // Stuck from the start: Steam keeps the menu's scroller where it was as the panel is
        // built anew. Measured as if they were not, which is over before anything is drawn.
        else if (tabsGap.current === null) {
            const style = tabRow.current.style;
            const position = style.position;
            style.position = "static";
            tabsGap.current = tabRow.current.getBoundingClientRect().top - cardRoom.current.getBoundingClientRect().bottom;
            style.position = position;
        }
        setTabsStuck(stuck);
        // Their names go as the panel scrolls on, and come back as it scrolls back,
        // the row going up to the card as they do; rows Steam scrolls to stay under
        // what is left of them.
        const fold = stuck ? tabsFold(scroller.scrollTop, tabsPinnedAt(scroller), TAB_FOLD_PX + TAB_GAP_FOLD_PX) : 0;
        foldTabs(tabRow.current, fold);
        if (paddingBefore.current === null) paddingBefore.current = scroller.style.scrollPaddingTop;
        scroller.style.scrollPaddingTop = `${tabsAt - TAB_GAP_FOLD_PX * fold + tabRow.current.offsetHeight}px`;
        pageRoomNow.current = givePageRoom(pinnedTop.current.parentElement, scroller, tabsPinnedAt(scroller) + TAB_FOLD_PX + TAB_GAP_FOLD_PX, pageRoomNow.current);
        // A card as tall as before leaves the tabs pinned at the same place. Now taller or
        // lower, as a recording begins or ends, it would be half folded there, or the names.
        const end = Math.round(cardRoom.current.getBoundingClientRect().bottom - scroller.getBoundingClientRect().top + scroller.scrollTop);
        const moved = end - (cardEnd.current ?? end);
        cardEnd.current = end;
        const at = tabsPinnedAt(scroller);
        const pinning = Date.now() - pinningSince.current < SMOOTH_MS;
        if (moved && !pinning && scrolledTo.current >= at - moved - 1) {
            scroller.scrollTo({ top: scrolledTo.current + moved, behavior: "instant" });
            scrolledTo.current = scroller.scrollTop;
            check.current();
            return;
        }
        // On its way there, as the menu opens: on to where that is now.
        if (moved && pinning) pinTabs(true);
        const start = pinning || (scroller.scrollTop >= at - 1 && scroller.scrollTop < at + PAGE_START);
        scroller.style.overflowAnchor = start ? "none" : "";
    };
    useEffect(() => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller) {
            setTabsStuck(false);
            foldTabs(tabRow.current, 0);
            return undefined;
        }
        scrolledTo.current = scroller.scrollTop;
        let openedAt = 0;  // the opening of the menu this has pinned them for
        const onScroll = () => {
            scrolledTo.current = scroller.scrollTop;
            check.current();
            // Opened again on a row of a short page, which Steam scrolls only as far as the
            // row needs: the card is not left half folded, as with a row touched.
            if (scroller.scrollTop > 0 && openedAt !== panelShownAt && Date.now() - panelShownAt < OPENING_MS
                && scroller.querySelector(".gpfocus")?.closest(".sr-tab-page")) {
                openedAt = panelShownAt;
                pinTabs();
            }
        };
        scroller.addEventListener("scroll", onScroll, { passive: true });
        return () => {
            scroller.removeEventListener("scroll", onScroll);
            if (paddingBefore.current !== null) scroller.style.scrollPaddingTop = paddingBefore.current;
            paddingBefore.current = null;
            scroller.style.overflowAnchor = "";
        };
    }, [tabsPinned]);
    // Drawn again: the card's notes and what is under it may have changed.
    useLayoutEffect(() => check.current());
    // Back from another side tab: what was not measured there, before the panel is drawn.
    const onShown = useRef<any>(null);
    onShown.current = () => {
        measurePin();
        check.current();
    };
    useEffect(() => {
        const Observer = pinnedTop.current?.ownerDocument?.defaultView?.ResizeObserver;
        if (!Observer) return undefined;
        let shown = laidOut();
        const observer = new Observer(() => {
            const now = laidOut();
            if (now && !shown) onShown.current();
            shown = now;
        });
        observer.observe(pinnedTop.current);
        return () => observer.disconnect();
    }, [!!s]);
    // Where the panel is scrolled with the tabs just pinned: the start of their page
    // under them. The room under the card ends at the same place in the page.
    const tabsPinnedAt = (scroller: any) => Math.round(cardRoom.current.getBoundingClientRect().bottom
        - scroller.getBoundingClientRect().top + scroller.scrollTop + (tabsGap.current ?? 0) - tabsAt);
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
        pinningSince.current = Date.now();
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
        if (busy(next)) watchRecording();
        setS(next);
    }).catch(() => {}), [setS]);
    useEffect(() => {
        refresh();
        const timer = setInterval(refresh, POLL_MS);
        return () => clearInterval(timer);
    }, [refresh]);
    // The backend looks for a new version if it is time to: as often as this may ask.
    useEffect(() => { checkUpdate(false).then(setS).catch(() => {}); }, []);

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

    // So for the replay's button, as the game ends or a recording of its own capture starts: to
    // the record card. Beside one made of the replay it stays.
    const savesReplay = ["on", "starting"].includes(s?.replay?.state);
    const couldSave = useRef(false);
    useEffect(() => {
        if (couldSave.current && !savesReplay && !panelTop?.ownerDocument?.querySelector(".gpfocus")) takeSteamFocus(slotElements.toggle);
        couldSave.current = savesReplay;
    }, [savesReplay]);

    // Steam's options for screenshots, read each time the panel is drawn, and what is wrong
    // with the folder, looked at as their tab shows and as another folder is set.
    const shots = steamScreenshots();
    const [shotsOpen, setShotsOpen] = useState(shotsWereOpen);
    const [shotsProblem, setShotsProblem] = useState("");
    const [, redraw] = useState(0);
    const shotsShown = !!s && tab === "options";
    useEffect(() => {
        if (!shotsShown || !shots.folder) return undefined;
        let current = true;
        screenshotFolderProblem(shots.folder).then(({ problem }: any) => { if (current) setShotsProblem(problem); }).catch(() => {});
        return () => { current = false; };
    }, [shotsShown, shots.folder]);

    // A new version that was asked for: on to its card, at the top of the page, unless the
    // focus has left the button that asked.
    const [newsAsked, setNewsAsked] = useState(0);
    useEffect(() => {
        if (!newsAsked || !slotElements.updateCheck?.querySelector(".gpfocus")) return;
        takeSteamFocus(slotElements.update);
        pinTabs(true);
    }, [newsAsked]);
    const asking = useRef(false);  // pressed again meanwhile, GitHub is not asked again
    const askForUpdate = () => {
        if (asking.current) return;
        asking.current = true;
        checkUpdate(true).then((next: any) => {
            setS(next);
            if (next.update.version && !next.update.check_error) setNewsAsked((times: number) => times + 1);
        }).catch(() => {}).finally(() => { asking.current = false; });
    };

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
    // Where the planes cannot be read PipeWire records, whose colors are gamescope's.
    const showOriginal = method === "kms" && s.original_color && s.planes_usable;
    const original = s.prefs.original_colors;
    // How the screen looks meanwhile (original_color_note), "plain" for no change.
    const screen = String(s.original_color).replace(".srgb", "").replace(/^hdr(?=$|\.)/, "pale");
    // Kept as HDR10, or converted; the choice is there where the backend found HDR10 readable.
    const hdrChoices: string[] = s.hdr_games_choices || ["sdr"];
    const keepsHdr = s.prefs.hdr_games === "hdr";
    const hdrDisplay = capturing && !s.hdr10 && ["external", "external_sdr"].includes(s.hdr);
    const originalNote = t(`original.note.${original}`)
        + (original === "always" && !["plain", "pale.plain"].includes(screen) ? `. ${t(`original.screen.${screen}`)}` : "")
        // It goes on for hours: the screen is not changed for all of them (main.py's CompositeColors).
        + (original === "always" && s.prefs.replay ? `. ${t("original.replay")}` : "");
    const changeHdrPeak = (value: number) => saveSlider("hdr_peak", setHdrPeak, value, s, setS);
    const toggle = () => {
        if (Date.now() - panelShownAt < RECORD_GUARD_MS) return undefined;
        // Before anything else: it answers the press.
        if (!recording && s.prefs.sounds.start) playRecordingSound("start");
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
    // A recording was not made the usual way, and the log view, which says why, not opened since.
    const fallback = s.fallback_unseen ? t("log.fallback") : "";

    const replay = s.replay;
    // As the backend's settings_open: a change would clear what the replay holds.
    const replayLocks = idle && ["on", "starting"].includes(replay?.state);
    const locked = !idle || replayLocks;
    // Why, first in the tab, in one line. Without the microphone where it cannot be
    // changed either: ffmpeg records it, or it has failed.
    const micFree = replayLocks || s.mic_switchable || s.status === "starting";
    const lockNote = (mic: boolean) => (locked
        ? Row(h(OptionNote, { divider: true, first: true }, h("div", { style: { display: "flex", alignItems: "center", gap: "5px" } },
            h(LineIcon, { shapes: BUTTON_ICONS.lock, size: 13 }), t(`locked.${replayLocks ? "replay" : "recording"}${mic ? ".mic" : ""}`)))) : null);
    const kept = s.prefs.replay_seconds;
    // Beside the record card, while there is a game whose last seconds it can save.
    const canSave = savesReplay;
    const saveClip = () => {
        if (Date.now() - panelShownAt < RECORD_GUARD_MS) return;
        askReplay().then((next: any) => { if (next) setS(next); });
    };

    // Folded under a button, as the tools: Steam's two options that its settings leave out in
    // game mode, and what is saved of an HDR game besides Steam's own. What Steam no longer
    // lets be read or set is left out.
    const screenshots = () => {
        const settable = canSetSteamSettings();
        const copies = settable && shots.copies !== undefined;
        const folder = settable && !!shots.folder;
        const hdr = !!shots.folder && screenshotsHeard();
        const converts = hdr && s.prefs.hdr_screenshots === "plugin";
        if (!copies && !folder && !hdr) return [];
        // Only where something is to be saved there.
        const problem = shotsProblem && (shots.copies || s.prefs.hdr_screenshots !== HDR_SCREENSHOTS[0]) ? t(`shots.folder.${shotsProblem}`) : "";
        const unfold = () => {
            setShotsOpen(!shotsOpen);
            try {
                localStorage.setItem(SHOTS_KEY, shotsOpen ? "" : "open");
            }
            catch {
                // Only a convenience; they are folded next time.
            }
        };
        const button = Row(h(Slot, { id: "shots" }, h(ButtonItem, {
            layout: "below",
            bottomSeparator: shotsOpen ? "none" : "standard",
            onClick: unfold,
        }, h(DetailLabel, { icon: "shots", news: shotsOpen ? "" : problem, name: t("shots"), open: shotsOpen }, t("shots.note")))));
        if (!shotsOpen) return [button];
        const set = (name: "save_uncompressed_screenshots" | "screenshots_path", value: any) =>
            setSteamSetting(name, value).then(() => redraw((times: number) => times + 1)).catch(() => {});
        return [
            button,
            copies ? Row(h(Slot, { id: "shotCopies" }, h(ToggleField, {
                label: t("shots.copies"),
                description: t("shots.copies.note"),
                bottomSeparator: folder || hdr ? "none" : "standard",
                checked: shots.copies,
                controlled: true,
                onChange: (enabled: boolean) => set("save_uncompressed_screenshots", enabled),
            }))) : null,
            folder ? Row(h(Slot, { id: "shotFolder", menu: true }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: hdr ? "none" : "standard",
                // As the save folder's.
                onClick: () => {
                    pickFolder(shots.folder)
                        .finally(() => { if (menuOpenId === "shotFolder") restartMenuReturn(); })
                        .then((chosen) => (chosen ? set("screenshots_path", chosen) : null))
                        .catch(() => {});
                },
            }, h(DetailLabel, { icon: "folder", name: t("shots.folder") }, shots.folder)))) : null,
            problem ? Row(h(Note, { color: WARN_COLOR }, problem)) : null,
            hdr ? Row(h(Slot, { id: "shotHdr", menu: true }, h(MenuItem, {
                label: t("hdr.games"),
                bottomSeparator: "none",
                defaultOption: s.defaults?.hdr_screenshots,
                rgOptions: HDR_SCREENSHOTS.map((data) => ({ data, label: t(`shots.hdr.${data}`) })),
                selectedOption: s.prefs.hdr_screenshots,
                onChange: ({ data }: any) => setHdrScreenshots(data).then(setS).catch(() => {}),
            }))) : null,
            hdr ? Row(h(OptionNote, { divider: !converts }, t(`shots.hdr.${s.prefs.hdr_screenshots}.note${shots.copies ? ".copies" : ""}`))) : null,
            // Apart from the recordings': also in a game that the replay holds.
            converts ? Row(h(Slot, { id: "shotHighlights" }, h(ToggleField, {
                label: t("hdr.white"),
                description: t(s.prefs.hdr_screenshots_keep ? "shots.keep.on.note" : "shots.keep.off.note"),
                bottomSeparator: "standard",
                checked: !!s.prefs.hdr_screenshots_keep,
                onChange: (enabled: boolean) => setHdrScreenshotsKeep(enabled).then(setS).catch(() => {}),
            }))) : null,
        ];
    };

    // Under the settings, where the button there unfolds them.
    const tools = () => [
        Row(h(Slot, { id: "log", menu: true }, h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: openLog }, h(IconLabel, { icon: "log", news: fallback }, t("log"))))),
        Row(h(OptionNote, { divider: true }, t("log.note"))),
        Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: showTestPattern }, t("pattern"))),
        Row(h(OptionNote, { divider: true }, t("pattern.note"))),
    ];

    // Last there: the plugin itself. What a look finds shows at the top of the tab.
    const updates = () => [
        Row(h(Slot, { id: "updateCheck" }, h(ButtonItem, {
            layout: "below",
            bottomSeparator: "none",
            onClick: askForUpdate,
        }, h(DetailLabel, { icon: "update", name: t("update.check"), side: s.update.installed }, updateLine(s.update))))),
        Row(h(Slot, { id: "updateAuto" }, h(ToggleField, {
            label: t("update.auto"),
            description: t("update.auto.note"),
            bottomSeparator: "none",
            checked: !!s.prefs.update_check,
            onChange: (enabled: boolean) => setUpdateCheck(enabled).then(setS).catch(() => {}),
        }))),
        // Changed, it looks at once.
        Row(h(Slot, { id: "updatePre" }, h(ToggleField, {
            label: t("update.pre"),
            description: t("update.pre.note"),
            bottomSeparator: "none",
            checked: !!s.prefs.update_prereleases,
            onChange: (enabled: boolean) => setUpdatePrereleases(enabled).then(setS).catch(() => {}),
        }))),
    ];

    const tabs: Record<string, () => any[]> = {
        display: () => [
            lockNote(false),
            Row(h(Slot, { id: "method", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.method,
                defaultLabel: "menu.default.recommended",
                label: t("method"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: ["kms", "pw"].map((data) => ({ data, label: t(`method.${data}`) })),
                selectedOption: method,
                onChange: (option: any) => choose(setMethod, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: locked }, t(`method.${method}.note`))),
            // Hidden where the backend has nothing to change (unknown vibrancy range).
            showOriginal ? Row(h(Slot, { id: "original", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.original_colors,
                label: t("original.label"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: ["auto", "always", "off"].map((data) => ({ data, label: t(`original.${data}`) })),
                selectedOption: s.prefs.original_colors,
                onChange: (option: any) => choose(setOriginalColors, option.data),
            }))) : null,
            showOriginal ? Row(h(OptionNote, { divider: true, disabled: locked }, originalNote)) : null,
            // Only where HEVC can be recorded: else there is nothing to choose.
            s.video_codecs.length > 1 ? Row(h(Slot, { id: "videoCodec", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.video_codec,
                label: t("video.codec"),
                bottomSeparator: s.prefs.video_codec === "hevc" ? "none" : "standard",
                disabled: locked,
                rgOptions: s.video_codecs.map((data: string) => ({ data, label: t(`video.codec.${data}`) })),
                selectedOption: s.prefs.video_codec,
                onChange: (option: any) => choose(setVideoCodec, option.data),
            }))) : null,
            // H.264 opens anywhere: nothing to tell.
            s.video_codecs.length > 1 && s.prefs.video_codec === "hevc" ? Row(h(OptionNote, { divider: true, disabled: locked },
                t("video.note.hevc"))) : null,
            Row(h(Slot, { id: "quality", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.quality,
                label: t("quality"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: qualityOptions,
                selectedOption: s.prefs.quality,
                onChange: (option: any) => choose(setQuality, option.data),
            }))),
            custom ? Row(h(Slot, { id: "customMbps" }, h(SliderField, {
                label: t("bitrate.custom"),
                bottomSeparator: "none",
                disabled: locked,
                value: s.prefs.custom_mbps,
                min: minMbps,
                max: maxMbps,
                step: 1,
                showValue: true,
                valueSuffix: " Mbps",
                onChange: changeCustomMbps,
            }))) : null,
            Row(h(OptionNote, { divider: true, disabled: locked }, custom
                ? t("bitrate.custom.note", { rate: s.prefs.custom_mbps })
                : t("bitrate", { rate: mbps(s.preview_kbps["800"]), rate1080: mbps(s.preview_kbps["1080"]) }))),
            // As in Steam's own recording settings: the choices and what they are called.
            Row(h(Slot, { id: "maxHeight", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.max_height,
                label: t("height"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: s.max_heights.map((data: number) => ({ data, label: data ? t("height.pixels", { height: data }) : t("height.none") })),
                selectedOption: s.prefs.max_height,
                onChange: (option: any) => choose(setMaxHeight, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: locked }, t("height.note"))),
            Row(h(Slot, { id: "fps", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.fps,
                label: t("fps"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: [60, 30].map((data) => ({ data, label: `${data} FPS` })),
                selectedOption: s.prefs.fps,
                onChange: (option: any) => choose(setFps, option.data),
            }))),
            // No line at the end of the tab, where the HDR options are not.
            Row(h(OptionNote, { divider: showHdr, disabled: locked }, t("fps.note"))),
            showHdr && hdrChoices.length > 1 ? Row(h(Slot, { id: "hdrGames", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.hdr_games,
                label: t("hdr.games"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: hdrChoices.map((data) => ({ data, label: t(`hdr.games.${data}`) })),
                selectedOption: s.prefs.hdr_games,
                onChange: (option: any) => choose(setHdrGames, option.data),
            }))) : null,
            showHdr && hdrChoices.length > 1 ? Row(h(OptionNote, { divider: true, disabled: locked }, t(`hdr.games.${s.prefs.hdr_games}.note`))) : null,
            showHdr ? Row(h(Slot, { id: "hdrPeak" }, h(SliderField, {
                label: t("hdr.peak"),
                bottomSeparator: "none",
                disabled: locked,
                value: peakValue,
                min: minPeak,
                max: maxPeak,
                step: 10,
                showValue: true,
                valueSuffix: " nits",
                onChange: changeHdrPeak,
            }))) : null,
            // The conversion's own, and at the end of the tab without it.
            showHdr ? Row(h(OptionNote, { divider: !keepsHdr, disabled: locked }, t(keepsHdr ? "hdr.peak.hdr.note" : "hdr.note"))) : null,
            showHdr && !keepsHdr ? Row(h(Slot, { id: "hdrPaperWhite" }, h(ToggleField, {
                label: t("hdr.white"),
                description: t(keepHighlights ? "hdr.white.300.note" : "hdr.white.203.note"),
                bottomSeparator: "none",
                disabled: locked,
                checked: keepHighlights,
                onChange: (enabled: boolean) => choose(setHdrPaperWhite, enabled ? paperWhiteOn : paperWhiteOff),
            }))) : null,
        ],
        audio: () => [
            lockNote(micFree),
            // Game sound and microphone alike.
            Row(h(Slot, { id: "audioCodec", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.audio_codec,
                label: t("audio.codec"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: s.audio_codecs.map((data: string) => ({ data, label: t(`audio.codec.${data}`) })),
                selectedOption: s.prefs.audio_codec,
                onChange: (option: any) => choose(setAudioCodec, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: locked }, t(`audio.note.${s.prefs.audio_codec}`))),
            Row(h(Slot, { id: "audioKbps", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.audio_kbps,
                label: t("audio.kbps"),
                bottomSeparator: "standard",
                disabled: locked,
                rgOptions: s.audio_kbps_choices.map((data: number) => ({ data, label: `${data} kbps` })),
                selectedOption: s.prefs.audio_kbps,
                onChange: (option: any) => choose(setAudioKbps, option.data),
            }))),
            Row(h(Slot, { id: "mic" }, h(ToggleField, {
                label: t("mic"),
                bottomSeparator: "none",
                disabled: locked && !s.mic_switchable,
                controlled: true,  // else it stays drawn on where there is none to turn on
                checked: s.prefs.mic,
                onChange: (enabled: boolean) => setMic(enabled).then(setS),
            }))),
            // Shown with the microphone off too, but then they do nothing.
            Row(h(Slot, { id: "micMono" }, h(ToggleField, {
                label: t("mic.mono"),
                description: t("mic.mono.note"),
                bottomSeparator: "none",
                disabled: locked || !s.prefs.mic,
                checked: s.prefs.mic_mono,
                onChange: (enabled: boolean) => setMicMono(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "micMode" }, h(ToggleField, {
                label: t("mic.separate"),
                bottomSeparator: "none",
                disabled: locked || !s.prefs.mic,
                checked: s.prefs.mic_mode === "separate",
                onChange: (enabled: boolean) => setMicMode(enabled ? "separate" : "mix").then(setS),
            }))),
            Row(h(OptionNote, { disabled: locked || !s.prefs.mic }, t(`mic.note.${s.prefs.mic_mode}`))),
        ],
        // All of it shows with the replay off too, to be set first.
        replay: () => (!replay ? [] : [
            Row(h(Slot, { id: "replay" }, h(ToggleField, {
                label: t("replay"),
                description: t(`replay.${replay.behind ? "behind" : replay.state}`, { length: replayLength(kept) }),
                bottomSeparator: "standard",
                checked: !!s.prefs.replay,
                onChange: (enabled: boolean) => setReplay(enabled).then(setS).catch(() => {}),
            }))),
            Row(h(Slot, { id: "replaySeconds" }, h(SliderField, {
                // Steam's own value is a bare number with a suffix.
                label: h("div", { style: { flex: 1, display: "flex", justifyContent: "space-between" } }, h("span", null, t("replay.length")), h("span", null, replayLength(kept))),
                description: h(LengthMarks, { seconds: replay.seconds, kept }),
                bottomSeparator: "standard",
                // By their place among them: they are not all as far apart.
                value: Math.max(replay.seconds.indexOf(kept), 0),
                min: 0,
                max: replay.seconds.length - 1,
                step: 1,
                onChange: (value: number) => saveSlider("replay_seconds", setReplaySeconds, replay.seconds[value], s, setS),
            }))),
            // Not locked while the replay runs: it goes on.
            Row(h(Slot, { id: "replayGameOnly" }, h(ToggleField, {
                label: t("replay.game"),
                description: t(s.prefs.method === "kms" ? "replay.game.note" : "replay.game.note.pw"),
                bottomSeparator: "standard",
                checked: !!s.prefs.replay_game_only,
                onChange: (enabled: boolean) => setReplayGameOnly(enabled).then(setS).catch(() => {}),
            }))),
            Row(h(Slot, { id: "replayShortcut" }, h(ToggleField, {
                label: t("replay.shortcut"),
                description: glyphText(t("replay.shortcut.note")),
                bottomSeparator: "none",
                checked: !!s.prefs.replay_shortcut,
                onChange: (enabled: boolean) => setReplayShortcut(enabled).then(setS).catch(() => {}),
            }))),
            Row(h(Slot, { id: "replayButtons", menu: true }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "standard",
                onClick: () => openShortcut("replay", s, setS),
            }, shortcutGlyphs(s.prefs.replay_shortcut_buttons)))),
            // As the game alone: what is kept stays.
            !achievementsHeard() ? null : Row(h(Slot, { id: "replayAchievements" }, h(ToggleField, {
                label: t("replay.achievements"),
                description: t("replay.achievements.note"),
                bottomSeparator: "standard",
                checked: !!s.prefs.replay_achievements,
                onChange: (enabled: boolean) => setReplayAchievements(enabled).then(setS).catch(() => {}),
            }))),
            Row(h(Slot, { id: "replayStore" }, h(StoreSlider, {
                suits: replay.suits,
                store: s.prefs.replay_store,
                onChange: (store: string) => saveSlider("replay_store", setReplayStore, store, s, setS),
            }))),
            Row(h(StoreNote, { replay, prefs: s.prefs, recording: !idle })),
        ]),
        options: () => [
            s.update.version ? Row(h(UpdateCard, { key: "update", s })) : null,
            Row(h(Slot, { id: "closeOnStart" }, h(ToggleField, {
                label: t("close_on_start"),
                bottomSeparator: "standard",
                checked: !!s.prefs.close_on_start,
                onChange: (enabled: boolean) => setCloseOnStart(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "sounds" }, h(SoundButtons, {
                sounds: s.prefs.sounds,
                onChange: (sound: string, enabled: boolean) => setSound(sound, enabled).then(setS).catch(() => {}),
            }))),
            Row(h(Slot, { id: "savedToast" }, h(ToggleField, {
                label: t("saved_toast"),
                description: t("saved_toast.note"),
                bottomSeparator: "standard",
                checked: s.prefs.saved_toast !== false,
                onChange: (enabled: boolean) => setSavedToast(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "shortcut" }, h(ToggleField, {
                label: t("shortcut"),
                description: glyphText(t("shortcut.note")),
                bottomSeparator: "none",
                checked: !!s.prefs.shortcut,
                onChange: (enabled: boolean) => setShortcut(enabled).then(setS),
            }))),
            // Also while it is off: the buttons can be chosen first.
            Row(h(Slot, { id: "shortcutButtons", menu: true }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "standard",
                onClick: () => openShortcut("record", s, setS),
            }, shortcutGlyphs(s.prefs.shortcut_buttons)))),
            ...screenshots(),
            // Always works: what it unfolds is turned off by itself while it cannot be used.
            Row(h(Slot, { id: "tools" }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: s.prefs.tools ? "none" : "standard",
                onClick: () => setTools(!s.prefs.tools).then(setS).catch(() => {}),
            }, h(DetailLabel, { icon: "tools", news: s.prefs.tools ? "" : fallback, name: t("tools"), open: !!s.prefs.tools }, t("tools.note"))))),
            ...(s.prefs.tools ? tools() : []),
            ...updates(),
        ],
        saved: () => [
            // The newest recording in the save folder, also after a restart; opens the player on it.
            s.latest_file ? Row(h(Slot, { key: "last", id: "last" }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: () => openLastRecording(s.latest_file),
            }, h(DetailLabel, { icon: "last", name: t("last") }, recordingName({ name: basename(s.latest_file) }, true))))) : null,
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
            typeof openFilePicker === "function" ? Row(h(Slot, { key: "change", id: "change", menu: idle }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: () => {
                    if (!idle) return;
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
                disabled: !idle,
                onClick: () => setOutputDir("").then(setS).catch(() => {}),
            }, t("folder.default"))) : null,
            // Any card's or USB drive's, not only the save folder's.
            s.drives_mounted ? Row(h(Slot, { key: "eject", id: "eject", menu: idle && !s.transfer?.running }, h(ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                disabled: !idle || !!s.transfer?.running,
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
            // The card in the same place with the replay's button beside it or not, or it
            // would be another card to Steam, and lose the focus.
            Row(h(Focusable, { "flow-children": "row", style: { display: "flex", gap: "8px" } }, h("div", { style: { flex: 1, minWidth: 0 } }, h(Slot, { id: "toggle" }, h(RecordCard, {
                narrow: canSave,
                mic: capturing ? s.mic_recorded : idle && s.prefs.mic,
                action: recording ? "stop" : idle ? "start" : "",
                icon: recording || (capturing && s.status === "starting") || s.status === "saving" ? "stop" : idle || s.status === "starting" ? "start" : "",
                // Ready, it says what a press does, and how it would record.
                title: idle ? t("action.start") : capturing ? null : t(`status.${s.status}`),
                notes: [
                    idle ? h(Note, { key: "ready" }, withMic(s.prefs.mic, `${canSave ? "" : `${t("status.idle")} · `}${t(`method.${method}`)} · ${s.prefs.fps} FPS`)) : null,
                    capturing ? h(Note, { key: "size" }, t("active", { width: s.size[0], height: s.size[1], rate: mbps(s.kbps) })) : null,
                    capturing ? h(Note, { key: "fps" }, withMic(s.mic_recorded && !hdrDisplay, `${s.fps} FPS ${s.hdr10 ? "HDR" : s.hdr && s.hdr !== "external_sdr" ? "HDR → SDR" : "SDR"}`)) : null,
                    // On its own line: appended above it wrapped.
                    hdrDisplay ? h(Note, { key: "hdr" }, withMic(s.mic_recorded, t(`hdr.${s.hdr}`))) : null,
                    // A copy or move runs beside a recording or on its own.
                    transfer ? h(Note, { key: "transfer" }, t(transfer.key, transfer.values)) : null,
                ],
                timer: capturing ? formatTime(Math.floor(elapsed)) : null,
                capturing,
                toneOf: capturing || s.status === "saving" ? "capturing" : idle || s.status === "starting" ? "start" : "",
                onPress: toggle,
            }))), canSave ? h("div", { key: "replay" }, h(ReplaySaveButton, {
                ready: replay.state === "on", saving: replay.saving, onPress: saveClip,
            })) : null))))),
        // A PanelSection's margin under the card, and as much again as it has folded.
        h("div", { ref: cardRoom, className: "sr-card-room", style: { height: `calc(${CARD_ROOM}px + var(--sr-card-cut, 0px))` } }),
        // Not pinned: an error with its buttons took much of the panel. Up into the room
        // above, as close to the card as they were in its section.
        s.error ? h("div", { style: { marginTop: `${-CARD_ROOM}px` } }, h(PanelSection, null, ScrollGroup(
            // Apart from the card above it as the card is from the title.
            Row(h("div", { className: "sr-error", style: { paddingTop: "8px" } },
                h(Note, { color: [...SAVED_NOTES, "replay_elsewhere"].includes(s.error) ? WARN_COLOR : ERROR_COLOR }, t(`err.${s.error}`) + (s.error_detail ? ` (${s.error_detail})` : "")))),
            DRIVE_ERRORS.includes(s.error) && idle && s.output_removable ? Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", disabled: remounting, onClick: remount }, t("remount"))) : null,
            Row(h(ButtonItem, { layout: "below", bottomSeparator: "none", onClick: () => clearError().then(setS) }, t("dismiss"))),
        ))) : null,
        h(TabRow, { tab, onTab: setTab, news: { options: fallback ? { label: fallback } : s.update.version ? { label: t("update.new", { version: s.update.version }), color: NEW_COLOR } : null }, stickAt: tabsPinned ? tabsAt : null, stuck: tabsStuck, cover: TABS_GAP, rowRef: tabRow, pin: () => pinTabs(true) }),
        // A row touched shows the tabs pinned over its page, as a row reached from them does.
        h(TabPage, { tab, onTap: tabsPinned ? () => pinTabs() : undefined }, h("style", null, MENU_STYLE), h(PanelSection, null, ScrollGroup(...tabs[tab]()))),
        // Empty but on short pages: the Saved tab's.
        h("div", { className: "sr-page-room", style: { height: "var(--sr-page-room, 0px)" } }),
    );
}
