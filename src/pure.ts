// Layer 1: calculations with no Steam, Decky or React in them. Tested by
// tests/js/pure.test.mjs, which runs this file as it is.

// A state with the slider values still on their way to the backend put over its own.
export function withPendingPrefs(next: any, pendingPrefs: Record<string, any>) {
    if (!next?.prefs || !Object.keys(pendingPrefs).length) return next;
    const result = { ...next, prefs: { ...next.prefs, ...pendingPrefs } };
    if ("custom_mbps" in pendingPrefs && next.prefs.quality === "custom") {
        const kbps = pendingPrefs.custom_mbps * 1000;
        result.preview_kbps = { 800: kbps, 1080: kbps };
    }
    return result;
}

// Korean for a Korean locale, English for every other one.
export function pickLang(locale: unknown): string {
    return String(locale).toLowerCase().startsWith("ko") ? "ko" : "en";
}

// The text in the given language, else in English, else the key itself.
export function translate(strings: Strings, lang: string, key: string, values?: Record<string, string | number>): string {
    let text = strings[lang]?.[key] ?? strings.en[key] ?? key;
    for (const [name, value] of Object.entries(values || {})) {
        text = text.replace(`{${name}}`, String(value));
    }
    return text;
}
type Strings = Record<string, Record<string, string>>;

export function formatTime(seconds: number): string {
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const pad = (value: number) => String(value).padStart(2, "0");
    return hours ? `${hours}:${pad(minutes % 60)}:${pad(seconds % 60)}` : `${pad(minutes)}:${pad(seconds % 60)}`;
}

export function mbps(kbps: number): string {
    return String(Math.round(kbps / 100) / 10);
}

export function basename(path: string): string {
    return String(path).split("/").pop()!;
}

export function recordingLabel(item: any): string {
    // Recording_20261119-042029_kms.mp4 -> 2026-11-19 04:20:29 · KMS
    const match = /^Recording_(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})_(.+)\.mp4$/.exec(item.name);
    if (!match) return item.name;
    const [, y, mo, d, hh, mm, ss, kind] = match;
    const method = { kms: "KMS", pw: "PipeWire" }[kind] ?? kind;
    return `${y}-${mo}-${d} ${hh}:${mm}:${ss} · ${method}`;
}

export function sizeLabel(bytes: number): string {
    return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

// A recording's size and set frame rate from the backend's meta: "2560×1440 · 60 FPS".
// 59.94 shows as 60, as Steam and the panel do; a missing part is left out.
export function videoLabel(info: any): string {
    const parts = [];
    if (info?.width > 0 && info?.height > 0) parts.push(`${info.width}×${info.height}`);
    if (info?.fps > 0) parts.push(`${Math.round(info.fps)} FPS`);
    return parts.join(" · ");
}

export function durationLabel(seconds: number): string {
    if (!(seconds > 0)) return "";
    const total = Math.round(seconds);
    const pad = (value: number) => String(value).padStart(2, "0");
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total / 60) % 60;
    return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}

// At least this many columns; more on wide screens, while cards stay as wide as
// on Deck (183 px there: three in 573).
export const ALBUM_COLUMNS = 3;
const ALBUM_CARD_MIN = 180;
export const ALBUM_GAP = 12;
// As many columns as fit cards of Deck's size in a row this wide.
export function albumColumns(width: number): number {
    return Math.max(ALBUM_COLUMNS, Math.floor((width + ALBUM_GAP) / (ALBUM_CARD_MIN + ALBUM_GAP)));
}

// The video box's height: the scroller's, less the gaps and the rest of the dialog.
export function playerBoxMax(scrollerHeight: number, gap: number, frame: number): number {
    return Math.floor(scrollerHeight - 2 * gap - frame);
}

// Wide enough for a box that tall at the screen's shape, within the room there is.
export function playerDialogWidth(box: number, screenWidth: number, screenHeight: number, sides: number, room: number): number {
    return Math.floor(Math.min(box * screenWidth / screenHeight + sides, room));
}

// Full screen: a video the size of the screen is drawn one video pixel per screen
// pixel, at a whole-pixel offset, in CSS px. Steam's page rounds its size up
// (854x534 at 1.5 for Deck's 1280x800), and filling it scaled the video by
// 1281/1280, which blurred every pixel; hence the one pixel of slack. null for any
// other size, which is scaled to fill the screen: a smaller one drawn one to one
// left a black border around it on a larger screen.
const SCREEN_ROUNDING = 1;

export function pixelExactBox(videoWidth: number, videoHeight: number, pageWidth: number, pageHeight: number, ratio: number) {
    if (!(videoWidth > 0 && videoHeight > 0 && ratio > 0)) return null;
    const width = Math.floor(pageWidth * ratio);
    const height = Math.floor(pageHeight * ratio);
    const fits = (video: number, screen: number) => video <= screen && screen - video <= SCREEN_ROUNDING;
    if (!fits(videoWidth, width) || !fits(videoHeight, height)) return null;
    return {
        left: Math.floor((width - videoWidth) / 2) / ratio,
        top: Math.floor((height - videoHeight) / 2) / ratio,
        width: videoWidth / ratio,
        height: videoHeight / ratio,
    };
}

export function readVarint(bytes: Uint8Array, at: number): [number, number] {
    let value = 0;
    let scale = 1;
    while (at < bytes.length) {
        const byte = bytes[at++];
        value += (byte & 0x7f) * scale;
        scale *= 128;
        if (!(byte & 0x80)) break;
    }
    return [value, at];
}

// Top-level varint fields of a protobuf message, by field number.
export function readVarintFields(data: string | ArrayBuffer | Uint8Array): Record<number, number> {
    const bytes = typeof data === "string" ? Uint8Array.from(atob(data), (c: string) => c.charCodeAt(0))
        : data instanceof Uint8Array ? data : new Uint8Array(data);
    const fields: Record<number, number> = {};
    let at = 0;
    while (at < bytes.length) {
        let key: number;
        [key, at] = readVarint(bytes, at);
        const type = key % 8;
        const field = Math.floor(key / 8);
        if (type === 0) {
            let value: number;
            [value, at] = readVarint(bytes, at);
            fields[field] = value;
        }
        else if (type === 1) at += 8;
        else if (type === 5) at += 4;
        else if (type === 2) {
            let length;
            [length, at] = readVarint(bytes, at);
            at += length;
        }
        else break;
    }
    return fields;
}
