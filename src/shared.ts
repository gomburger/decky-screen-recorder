// Layer 4: what the parts of the UI draw with.

import { createElement, useState } from "react";
import { lengthText, pickLang, recordingLabel, translate } from "./pure";
import { steamLocale } from "./steam-internals";
import { STRINGS } from "./strings";

// Loosely typed: Steam's components take props their types do not list.
export const h: any = createElement;
export const RECORDING_COLOR = "#ff6b6b";
export const IDLE_COLOR = "#9aa4ae";
export const ERROR_COLOR = "#ff7a7a";
export const WARN_COLOR = "#ffc83d";
export const NEW_COLOR = "#1a9fff";
export const NOTE = { fontSize: "12px", lineHeight: "16px", color: "#b8bcbf", whiteSpace: "pre-line" };
export const FILE_NAME = { fontSize: "12px", lineHeight: "16px", color: "#d6dade", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" };
export const CARD = {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    minHeight: "48px",
    padding: "10px 14px",
    borderRadius: "8px",
    boxSizing: "border-box",
};
// Decky's file picker, choosing a folder.
export const FOLDER_PICKER = 1;
export const DOT = { width: "10px", height: "10px", borderRadius: "50%", flexShrink: 0 };

export const LANG = pickLang(steamLocale());

export function t(key: string, values?: Record<string, string | number>): string {
    return translate(STRINGS, LANG, key, values);
}

// A length of the instant replay, in words.
export function replayLength(seconds: number): string {
    const { key, values } = lengthText(seconds);
    return t(key, values);
}

// A recording's date and how it was made (recordingLabel), in words.
export function recordingName(item: any, short = false): string {
    return recordingLabel(item, { replay: t("replay.clip"), recovered: t("log.recovered"), recoveredReplay: t("replay.clip.recovered"), cut: t("trim.made") }, short);
}

// The Quick Access title class casts a dark 12 px shadow (for the panel header);
// in a modal it darkened whatever sat under the title.
export const MODAL_TITLE = { marginBottom: "12px", boxShadow: "none" };

// A camera's shutter: the plugin's icon in Decky's list, and the record button's with
// a red dot.
export const SOLID = { fill: "currentColor", stroke: "none" };
export const shutter = (dot = "currentColor") => [["circle", { cx: 12, cy: 12, r: 9.5 }], ["circle", { cx: 12, cy: 12, r: 5.6, ...SOLID, fill: dot }]];

// The instant replay's: an arrow winding back around what is recorded.
export const REPLAY_ICON = [["path", { d: "M3.4 11.4A8.6 8.6 0 1 1 5.61 17.75", strokeWidth: 2.2 }],
    ["path", { d: "M0.2 11.2h6.4L3.4 15.4z", fill: "currentColor", strokeWidth: 0.8 }], ["circle", { cx: 12, cy: 12, r: 2.6, ...SOLID }]];

// An icon drawn in lines in the text's color, on a 24 px square, from [tag, props] pairs.
export function LineIcon({ shapes, size = 20 }: any) {
    return h("svg", { viewBox: "0 0 24 24", width: size, height: size, fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round", style: { flex: "none", overflow: "visible" } },
        shapes.map(([shape, props]: any, key: number) => h(shape, { key, ...props })));
}

// A turn back, to how it was.
export const RESET_SHAPES = [["path", { d: "M4 4v5h5" }], ["path", { d: "M4.6 9A8 8 0 1 1 4 13.5" }]];

// Steam's HDR badge, as its quick settings draw it (2026-12-27).
const HDR_BADGE = {
    background: "linear-gradient(136deg, #81399a 8%, #0094a2 90.05%)", borderRadius: "4px", padding: "2px 8px", color: "#ffffff",
    fontSize: "12px", lineHeight: "20px", fontWeight: 800, letterSpacing: "1px",
};

export function HdrBadge() {
    return h("div", { style: HDR_BADGE }, "HDR");
}

// LineIcon with something new to see behind it, which label names: a dot over its corner.
// Its lines are cut away 2 px around the dot, whatever is behind them: a tab, a button,
// or either in focus. size: a CSS length, of which the dot is a share.
export function DottedIcon({ shapes, label, color = "#ffc107", size = "20px" }: any) {
    const share = (of20: number) => `calc(${size} * ${of20 / 20})`;
    const cut = `radial-gradient(circle ${share(5)} at ${share(19.5)} ${share(3)}, transparent 95%, #000)`;
    return h("div", { style: { position: "relative", display: "flex", flex: "none" } },
        h("div", { style: { display: "flex", maskImage: cut, WebkitMaskImage: cut } }, h(LineIcon, { shapes, size })),
        h("div", { role: "img", "aria-label": label, style: {
            position: "absolute", left: share(16.5), top: 0, width: share(6), height: share(6), borderRadius: "50%", background: color,
        } }));
}

// The mark on a button that opens a list.
export function Chevron() {
    return h("svg", { viewBox: "0 0 24 24", width: 18, height: 18, fill: "none", stroke: "currentColor", strokeWidth: 2.5, strokeLinecap: "round", strokeLinejoin: "round", style: { flex: "none", opacity: 0.7 } },
        h("path", { d: "M6 9l6 6 6-6" }));
}

const NAMED = ["up", "down", "left", "right", "menu", "view", "qam"];
export const buttonLabel = (name: string) => (NAMED.includes(name) ? t(`button.${name}`) : name.toUpperCase());

// Steam's own pictures of the Deck's buttons: white shapes with the sign cut out. Used
// as a mask, so that they take the text's color, dark on a focused button. The wide
// ones fill less of their square: drawn larger, they are about as tall as the rest.
const WIDE: Record<string, string> = { steam: "sd_button_steam", qam: "sd_button_aux", menu: "sd_button_menu", view: "sd_button_view" };
const glyphFile = (name: string) => WIDE[name]
    ?? (/^[lr]3$/.test(name) ? `shared_${name[0]}stick_click`
        : /^[lr]\d$/.test(name) ? `sd_${name}`
            : name.length === 1 ? `shared_button_${name}` : `shared_dpad_${name}`);

// Inline, it sits in a line of text as tall as the line: 16 px in a note, its bottom
// a little under the text's.
export function ButtonGlyph({ name, height = 20, inline = false }: any) {
    const [missing, setMissing] = useState(false);
    if (missing) return h("span", null, buttonLabel(name));
    const url = `https://steamloopback.host/steaminputglyphs/${glyphFile(name)}.svg`;
    const size = `${(name === "steam" ? 50 : WIDE[name] ? 44 : 20) * height / 20}px`;
    const place = inline ? { display: "inline-block", verticalAlign: "-4px", margin: "0 1px" } : { display: "block" };
    return h("span", {
        role: "img",
        "aria-label": buttonLabel(name),
        style: { ...place, width: size, height: `${height}px`, flexShrink: 0, background: "currentColor", WebkitMask: `url(${url}) center / ${size} ${size} no-repeat` },
    }, h("img", { src: url, alt: "", style: { display: "none" }, onError: () => setMissing(true) }));
}

// A note's text with {steam}, {qam} and other buttons in it drawn with their pictures.
export function glyphText(text: string) {
    return h("span", null, ...text.split(/\{(\w+)\}/).map((part, at) => (at % 2 ? h(ButtonGlyph, { name: part, height: 16, inline: true }) : part)));
}
