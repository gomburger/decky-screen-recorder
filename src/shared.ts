// Layer 4: what the parts of the UI draw with.

import { createElement, useState } from "react";
import { pickLang, translate } from "./pure";
import { steamLocale } from "./steam-internals";
import { STRINGS } from "./strings";

// Loosely typed: Steam's components take props their types do not list.
export const h: any = createElement;
export const RECORDING_COLOR = "#ff6b6b";
export const IDLE_COLOR = "#9aa4ae";
export const ERROR_COLOR = "#ff7a7a";
export const WARN_COLOR = "#ffc83d";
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

const LANG = pickLang(steamLocale());

export function t(key: string, values?: Record<string, string | number>): string {
    return translate(STRINGS, LANG, key, values);
}

// The Quick Access title class casts a dark 12 px shadow (for the panel header);
// in a modal it darkened whatever sat under the title.
export const MODAL_TITLE = { marginBottom: "12px", boxShadow: "none" };

// A camera's shutter: the plugin's icon in Decky's list, and the record button's with
// a red dot.
export const SOLID = { fill: "currentColor", stroke: "none" };
export const shutter = (dot = "currentColor") => [["circle", { cx: 12, cy: 12, r: 9.5 }], ["circle", { cx: 12, cy: 12, r: 5.6, ...SOLID, fill: dot }]];

// An icon drawn in lines in the text's color, on a 24 px square, from [tag, props] pairs.
export function LineIcon({ shapes, size = 20 }: any) {
    return h("svg", { viewBox: "0 0 24 24", width: size, height: size, fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round", style: { flex: "none" } },
        shapes.map(([shape, props]: any, key: number) => h(shape, { key, ...props })));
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

// A note's text with {steam} and {qam} in it drawn with those buttons' pictures.
export function glyphText(text: string) {
    return h("span", null, ...text.split(/\{(steam|qam)\}/).map((part, at) => (at % 2 ? h(ButtonGlyph, { name: part, height: 16, inline: true }) : part)));
}
