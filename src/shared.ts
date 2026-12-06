// Layer 4: what the parts of the UI draw with.

import { createElement } from "react";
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
