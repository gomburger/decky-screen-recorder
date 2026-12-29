// Layer 6: the instant replay in the panel: the button beside the record card that saves
// it, the marks of its lengths, where it is kept, and what main.py says of that (replay_view).

import { Focusable, SliderField } from "@decky/ui";
import { aboutSize } from "./pure";
import { ERROR_COLOR, LineIcon, NOTE, REPLAY_ICON, WARN_COLOR, h, replayLength, t } from "./shared";

export const REPLAY_STORES = ["memory", "auto", "ssd"];

// How each place suits what is to be kept, in main.py's words (replay_places).
const SUIT_COLORS: Record<string, string> = { good: "#5fd38a", caution: WARN_COLOR, bad: ERROR_COLOR, possible: "#8b929a" };

// Steam's slider with three notches, each stretch of its track in the color of the
// notch it is around, 4 px apart. Its own class names change, but for the few it gives
// themes; the notches are found by where they are.
const NOTCHES = '.sr-replay-store [role="slider"] > .SliderControl + *';
const notchStyle = (at: number) => `${NOTCHES} > :nth-child(${at + 1}) > :last-child { color: var(--sr-suit-${at}); }
${NOTCHES} > :nth-child(${at + 1}) > :first-child { background: var(--sr-suit-${at}) !important; }`;
const STORE_STYLE = `.sr-replay-store [role="slider"] .SliderTrack { background: linear-gradient(90deg, var(--sr-suit-0) 0 calc(25% - 2px), transparent 0 calc(25% + 2px), var(--sr-suit-1) 0 calc(75% - 2px), transparent 0 calc(75% + 2px), var(--sr-suit-2) 0) !important; }
.sr-replay-store [role="slider"] .SliderTrack::before { display: none !important; }
.sr-replay-store [role="slider"] .SliderHandle { background: var(--sr-suit) !important; box-shadow: inset 0 0 0 5px #fff, 0 0 5px rgba(0, 0, 0, 0.35) !important; }
${NOTCHES} > * > :last-child { font-size: 12px; line-height: 14px; white-space: nowrap; letter-spacing: 0; text-transform: none; }
${NOTCHES} > :first-child > :last-child { transform: translateX(5px); }
${REPLAY_STORES.map((_, at) => notchStyle(at)).join("\n")}`;

// Under the length's slider, where its handle is for the shortest and each 5 minutes: the
// lengths are closer together up to 5 minutes, which Steam's own notches cannot be.
const HANDLE_IN = 12;  // the middle of the handle from the track's end, at either end
export function LengthMarks({ seconds, kept }: any) {
    const marks = seconds.filter((length: number, at: number) => !at || length % 300 === 0);
    return h("div", { className: "sr-length-marks", style: { position: "relative", height: "19px", fontSize: "11px", lineHeight: "13px", color: "#b8bcbf" } },
        ...marks.map((length: number) => h("div", {
            key: length,
            style: {
                position: "absolute", top: 0, transform: "translateX(-50%)", whiteSpace: "nowrap",
                left: `calc(${HANDLE_IN}px + (100% - ${2 * HANDLE_IN}px) * ${(seconds.indexOf(length) / (seconds.length - 1)).toFixed(4)})`,
                display: "flex", flexDirection: "column", alignItems: "center", gap: "2px",
                ...(length === kept ? { color: "#fff" } : {}),
            },
        },
            h("div", { style: { width: "2px", height: "4px", background: length === kept ? "#1a9fff" : "#8b929a" } }),
            h("span", null, replayLength(length)))));
}

export function StoreSlider({ suits, store, onChange }: any) {
    const colors = REPLAY_STORES.map((name) => SUIT_COLORS[suits[name]]);
    const at = Math.max(REPLAY_STORES.indexOf(store), 0);
    return h("div", { className: "sr-replay-store", style: { ...Object.fromEntries(colors.map((color, i) => [`--sr-suit-${i}`, color])), "--sr-suit": colors[at] } },
        h("style", null, STORE_STYLE),
        h(SliderField, {
            label: t("replay.store"),
            bottomSeparator: "none",
            value: at,
            min: 0,
            max: REPLAY_STORES.length - 1,
            step: 1,
            notchCount: REPLAY_STORES.length,
            notchTicksVisible: true,
            notchLabels: REPLAY_STORES.map((name, i) => ({ notchIndex: i, label: t(`replay.store.${name}`), value: i })),
            onChange: (value: number) => onChange(REPLAY_STORES[value]),
        }));
}

// What the choice comes to: how it suits, in its color, and why.
export function storeAdvice(replay: any, store: string): { color: string, head: string, why: string[] } {
    const { suits, auto_place: place } = replay;
    // Too little free to save one from memory (StoreNote says so): not said of the SSD as well.
    const full = suits.ssd === "bad" && !replay.clip_room;
    const why: Record<string, () => string> = {
        memory: () => t(`replay.memory.${suits.memory}`, { length: replayLength(replay.memory_seconds) }),
        ssd: () => t(`replay.ssd.${suits.ssd}`, aboutSize(suits.ssd === "bad" ? replay.ssd_room : replay.ssd_hour)),
    };
    const color = SUIT_COLORS[suits[store]];
    if (store !== "auto") return { color, head: t(`replay.${suits[store]}`), why: [why[store]()] };
    // All of it fits nowhere: why not, for both.
    if (suits.auto === "bad") return { color, head: t("replay.auto.bad"), why: [why.memory(), ...(full ? [why.ssd()] : [])] };
    return {
        color,
        head: t("replay.auto", { word: t(`replay.${suits.auto}`), store: t(`replay.auto.${place}`) }),
        // On the SSD though memory would hold it, as little of that is free: not that memory would do.
        why: suits.auto === "good" ? (place === "ssd" ? [t("replay.ssd.good", aboutSize(replay.ssd_hour))] : []) : [why.memory(), ...(full ? [why.ssd()] : [])],
    };
}

export function StoreNote({ replay, prefs, recording = false }: any) {
    const { color, head, why } = storeAdvice(replay, prefs.replay_store);
    const [width, height] = replay.size;
    return h("div", { style: NOTE },
        h("div", null, t("replay.size", { ...aboutSize(replay.bytes), width, height, length: replayLength(prefs.replay_seconds) })),
        h("div", { style: { color, fontWeight: "bold" } }, head),
        ...why.map((line) => h("div", { key: line }, line)),
        // Kept on the SSD, it would not start with so little: that is said already.
        replay.clip_room && prefs.replay_store !== "ssd" ? h("div", { key: "room", style: { color: WARN_COLOR } }, t("replay.room", aboutSize(replay.clip_room))) : null,
        replay.fat32 ? h("div", { key: "fat32", style: { color: WARN_COLOR } }, t("replay.fat32")) : null,
        ["on", "starting"].includes(replay.state) ? h("div", { key: "anew" }, t(recording ? "replay.anew.later" : "replay.anew")) : null);
}

// The button beside the record card, as tall as the card and folding with it, to its
// icon alone (the panel's --sr-card-fold). It has the card's edge in focus too. Faint
// while a press does nothing: before anything is kept, and while a clip is saved. It
// says no length: less than the one chosen is kept just after a clip or a start.
export function ReplaySaveButton({ ready, saving, onPress }: any) {
    const press = () => { if (ready && !saving) onPress(); };
    return h(Focusable, {
        className: "sr-record-card sr-replay-save",
        role: "button",
        "aria-label": t("replay.save.clip"),
        "aria-disabled": !ready || saving,
        noFocusRing: true,
        focusable: true,
        onOKActionDescription: ready && !saving ? t("replay.save.clip") : undefined,
        onActivate: press,
        onClick: press,
        style: {
            display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", boxSizing: "border-box",
            width: "48px", height: "100%", borderRadius: "8px", color: "#ffffff",
            background: "rgba(26, 159, 255, 0.32)", "--sr-edge": "#66c0f4", "--sr-edge-faint": "rgba(102, 192, 244, 0.3)",
        },
    },
        h("div", { style: { display: "flex", opacity: ready && !saving ? 1 : 0.4 } }, h(LineIcon, { shapes: REPLAY_ICON, size: 24 })),
        h("div", { style: {
            fontSize: "12px", lineHeight: "16px", fontWeight: "bold", whiteSpace: "nowrap", overflow: "hidden",
            height: "calc(16px * (1 - var(--sr-card-fold, 0)))", marginTop: "calc(3px * (1 - var(--sr-card-fold, 0)))", opacity: "calc(1 - var(--sr-card-fold, 0))",
        } }, saving ? t("replay.saving") : t("replay.save")));
}
