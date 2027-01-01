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

// Errors of a recording saved whole all the same: they say why it ended, or that it is in
// another folder.
export const SAVED_NOTES = ["slept", "file_limit", "saved_elsewhere"];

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

// names: what a clip of the instant replay is called, before its method, and what one of
// either kind is that was saved later (main.recover_leftovers). short: for one line of
// the panel, without the seconds, and what a clip was made with or how.
// cut: a part of another one, with its number from the second on. A file saved or copied
// where its name was taken has a number too (transfer_name in main.py), told in brackets.
const LABEL_NAMES = { replay: "Replay", recovered: "Recovered", recoveredReplay: "Recovered Replay", cut: "Trimmed" };
export function recordingLabel(item: any, names = LABEL_NAMES, short = false): string {
    // Recording_20261119-042029_kms.mp4 -> 2026-11-19 04:20:29 · KMS
    const match = /^Recording_(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})_(.+?)(_replay)?(?:_(\d+))?(?:(_cut)(?:_(\d+))?(?:_(\d+))?)?\.mp4$/.exec(item.name);
    if (!match) return item.name;
    const [, y, mo, d, hh, mm, ss, kind, clip, again, isCut, number, cutAgain] = match;
    const method = { kms: "KMS", pw: "PipeWire", recovered: names.recovered, replay_recovered: names.recoveredReplay }[kind] ?? kind;
    const numbered = (name: string, taken?: string) => taken && !short ? `${name} (${taken})` : name;
    const made = numbered(short && (clip || kind === "replay_recovered") ? names.replay : clip ? `${names.replay} ${method}` : method, again);
    const cut = isCut ? numbered(`${names.cut}${number ? ` ${number}` : ""}`, cutAgain) : "";
    return `${y}-${mo}-${d} ${hh}:${mm}${short ? "" : `:${ss}`} · ${!cut ? made : short ? cut : `${made} · ${cut}`}`;
}

// A length of time as the text for it: which one, and its values.
export function lengthText(seconds: number): { key: string, values: Record<string, number | string> } {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return { key: `length.${!m ? "s" : !s ? "m" : "ms"}`, values: { m, s } };
}

// About how much: "46 MB", "1.2 GB".
export function aboutSize(bytes: number): { size: string, unit: string } {
    const megabytes = bytes / 1024 ** 2;
    return megabytes < 1000 ? { size: String(Math.round(megabytes)), unit: "MB" } : { size: (megabytes / 1024).toFixed(1), unit: "GB" };
}

export function sizeLabel(bytes: number): string {
    return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

// A recording's size and set frame rate from the backend's meta: "2560×1440 · 60 FPS", and "HDR".
// 59.94 shows as 60, as Steam and the panel do; a missing part is left out.
export function videoLabel(info: any): string {
    const parts = [];
    if (info?.width > 0 && info?.height > 0) parts.push(`${info.width}×${info.height}`);
    if (info?.fps > 0) parts.push(`${Math.round(info.fps)} FPS`);
    if (info?.hdr) parts.push("HDR");
    return parts.join(" · ");
}

// The font size at which a text of that width at size loses what it runs over by, in
// quarters of a pixel and with one to spare: widths are told in whole pixels.
export function fittingSize(size: number, width: number, over: number, least: number): number {
    if (over <= 0 || width <= 0) return size;
    return Math.max(least, Math.floor(size * (width - over - 1) / width * 4) / 4);
}

// The line for a copy, move or cut that runs, as a string key and its values; null
// when none runs. index counts from 1 and stops at total.
export function transferLine(view: any): { key: string, values: Record<string, number> } | null {
    if (!view?.running) return null;
    const total = view.total ?? 0;
    return {
        key: `transfer.${view.mode === "move" || view.mode === "trim" ? view.mode : "copy"}.running`,
        values: { index: Math.min((view.index ?? 0) + 1, total), total, percent: view.percent ?? 0 },
    };
}

// The list shows at most this many recordings at a time; the player steps through all.
const PAGE_SIZE = 100;

// How far the pinned tabs' names are folded away, 0 to 1: as far as the panel is
// scrolled past where the tabs were pinned, over the names' height.
export function tabsFold(scrollTop: number, pinnedAt: number, height: number): number {
    return Math.min(Math.max((scrollTop - pinnedAt) / height, 0), 1);
}

// The record card pinned at the top folds from its full height to one line as the
// panel scrolls, pixel for pixel: how far (0 to 1), and how tall it is then.
export function cardFold(scrollTop: number, full: number, folded: number): { fold: number, height: number } {
    const room = Math.max(full - folded, 0);
    const fold = room > 0 ? Math.min(Math.max(scrollTop / room, 0), 1) : 0;
    return { fold, height: full - room * fold };
}

// Room to add under a page too short to scroll as far as `needed` (the tabs pinned
// and their names folded): what is missing, from what the scroller would reach
// without the room it has now (`room`), so the room does not feed on itself.
export function pageRoom(needed: number, scrollHeight: number, clientHeight: number, room: number): number {
    return Math.max(Math.ceil(needed - (scrollHeight - room - clientHeight)), 0);
}

// Whole rows of so many columns, up to PAGE_SIZE: 100 in three columns left one
// card alone on the last row (99 instead; 96 in six, 98 in seven).
export function pageSize(columns: number): number {
    return Math.max(columns, Math.floor(PAGE_SIZE / columns) * columns);
}

export function pageCount(total: number, size = PAGE_SIZE): number {
    return Math.max(1, Math.ceil(total / size));
}

// A page that is there: after deletes or a move the last one can be gone.
export function clampPage(page: number, total: number, size = PAGE_SIZE): number {
    return Math.min(Math.max(page, 0), pageCount(total, size) - 1);
}

// The selection with all of page added, or, when all of it was in, taken out;
// the other pages' selection stays.
export function togglePage(selected: Set<string>, page: string[]): Set<string> {
    const next = new Set(selected);
    const all = page.length > 0 && page.every((name) => next.has(name));
    for (const name of page) {
        if (all) next.delete(name);
        else next.add(name);
    }
    return next;
}

// The selected names in the list's order (newest first), leaving out any no
// longer in it.
export function selectedNames(items: any[], selected: Set<string>): string[] {
    return items.map((item) => item.name).filter((name) => selected.has(name));
}

// The selection with name added, or taken out when it was in.
export function toggleSelected(selected: Set<string>, name: string): Set<string> {
    const next = new Set(selected);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    return next;
}

export function durationLabel(seconds: number): string {
    if (!(seconds > 0)) return "";
    const total = Math.round(seconds);
    const pad = (value: number) => String(value).padStart(2, "0");
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total / 60) % 60;
    return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}

// A log time, "2026-12-15 14:20:05": its day as "today", "yesterday" or itself, and the
// time to the minute. now: the same clock, this device's.
export function logTime(time: string, now: Date): { day: string, clock: string } {
    const date = (days: number) => {
        const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() - days);
        return [day.getFullYear(), day.getMonth() + 1, day.getDate()].map((part) => String(part).padStart(2, "0")).join("-");
    };
    const [day, clock] = time.split(" ");
    return { day: day === date(0) ? "today" : day === date(1) ? "yesterday" : day, clock: clock.slice(0, 5) };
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

// The player's place once the recording at index is deleted and left of them are
// remaining: the one after it (older), or before it when it was the last; -1 when
// none is left and the player closes.
export function indexAfterDelete(index: number, remaining: number): number {
    return remaining > 0 ? Math.min(index, remaining - 1) : -1;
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

// A damaged stretch of a recording (a capture recovered from a pulled-out drive)
// stops the browser's player for good with a decode error. The player loads the
// file again past the spot: 1 s on, then twice as far each time it fails again
// before getting beyond its last skip, as the browser can go back to a broken
// packet seconds before the point asked for. null: give up and show the error.
const SKIP_TRIES = 5;
export interface Skip { target: number; tries: number }
export function skipPast(at: number, duration: number, last: Skip | null): Skip | null {
    const again = !!last && at <= last.target + 1;
    const tries = again ? last!.tries + 1 : 1;
    const target = (again ? Math.max(at, last!.target) : at) + 2 ** (tries - 1);
    if (tries > SKIP_TRIES || !Number.isFinite(duration) || target >= duration) return null;
    return { target, tries };
}

// A release's notes, as they are on GitHub: English, then a line across and Korean after
// an anchor of its own, with a link to it at the top. Those of one language; all of them
// where there is no such anchor.
const KOREAN_NOTES = '<a name="korean"></a>';
export function notesIn(notes: string, lang: string): string {
    const at = notes.indexOf(KOREAN_NOTES);
    if (at < 0) return notes;
    if (lang === "ko") return notes.slice(at + KOREAN_NOTES.length);
    return notes.slice(0, at).trimEnd().replace(/\n-{3,}$/, "").replace(/^\s*\[[^\]\n]*\]\(#korean\)/, "");
}

export interface NotePart { text: string; bold: boolean }
export type NoteBlock =
    | { kind: "heading" | "text"; parts: NotePart[] }
    | { kind: "item"; deep: boolean; parts: NotePart[] }
    | { kind: "table"; rows: NotePart[][][] }
    | { kind: "image"; url: string; alt: string };

// Pictures only from this plugin's own releases.
const NOTE_IMAGE = /^!\[([^\]]*)\]\((https:\/\/raw\.githubusercontent\.com\/gomburger\/decky-screen-recorder\/v[\w./-]+)\)$/;

// The words of a line: bold is kept, links are their words, pictures and HTML tags none.
function noteParts(line: string): NotePart[] {
    const words = line.replace(/!\[[^\]]*\]\([^)]*\)/g, "").replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/<[^>]*>/g, "");
    return words.split(/\*\*(.+?)\*\*/).map((text, at) => ({ text: text.replace(/`/g, "").replace(/\\([\\~*_`|[\]<>#-])/g, "$1"), bold: at % 2 === 1 }))
        .filter(({ text }) => text);
}

// As much of Markdown as the notes use: headings, lists of two levels, tables, pictures
// and text, by the line.
export function parseNotes(notes: string): NoteBlock[] {
    const blocks: NoteBlock[] = [];
    let rows: NotePart[][][] | null = null;
    for (const line of notes.split("\n")) {
        const text = line.trim();
        if (text.startsWith("|")) {
            const cells = text.replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
            if (cells.every((cell) => /^:?-+:?$/.test(cell))) continue;
            if (!rows) blocks.push({ kind: "table", rows: rows = [] });
            rows.push(cells.map(noteParts));
            continue;
        }
        rows = null;
        const image = NOTE_IMAGE.exec(text);
        if (image) {
            if (!image[2].includes("..")) blocks.push({ kind: "image", url: image[2], alt: image[1] });
            continue;
        }
        if (/^-{3,}$/.test(text)) continue;
        const heading = /^#+\s+(.*)/.exec(text);
        const item = /^[-*]\s+(.*)/.exec(text);
        const parts = noteParts((heading ?? item)?.[1] ?? text);
        if (!parts.some((part) => part.text.trim())) continue;
        if (heading) blocks.push({ kind: "heading", parts });
        else if (item) blocks.push({ kind: "item", deep: /^\s/.test(line), parts });
        else blocks.push({ kind: "text", parts });
    }
    return blocks;
}

// Left and right while a recording, or the part chosen of one, plays.
export const SEEK_SECONDS = 5;

// ---- Cutting a part out of a recording (trim.ts) ----

// keys: the seconds it can start at, a keyframe each (main.trim_points). It ends at any
// picture, chosen by half seconds.
export type CutSide = "start" | "end";
export interface Cut { start: number, end: number, side: CutSide, keys: number[], duration: number }
const CUT_STEP_SEC = 0.5;
// The shortest there is (main.TRIM_LEAST_SEC).
const CUT_LEAST_SEC = 0.5;
const CLOSE = 1e-6;
// Keyframes are not told to the last digit: two seconds on is the next one.
const KEY_SLACK_SEC = 0.01;

const starts = ({ keys, end }: Cut) => keys.filter((key, i) => !i || key <= end - CUT_LEAST_SEC + CLOSE);

// The side moved by that many seconds, by one step at least: to the next keyframe that far,
// or the next half second.
export function moveCut(cut: Cut, by: number): Partial<Cut> {
    const { start, end, side, duration } = cut;
    if (side === "start") {
        const keys = starts(cut);
        return { start: by > 0 ? keys.find((key) => key > start + CLOSE && key >= start + by - KEY_SLACK_SEC) ?? Math.max(start, keys[keys.length - 1])
            : keys.filter((key) => key < start - CLOSE && key <= start + by + KEY_SLACK_SEC).pop() ?? keys[0] };
    }
    const steps = Math.max(1, Math.round(Math.abs(by) / CUT_STEP_SEC));
    const place = by > 0 ? Math.floor(end / CUT_STEP_SEC + CLOSE) + steps : Math.ceil(end / CUT_STEP_SEC - CLOSE) - steps;
    return { end: Math.min(Math.max(place * CUT_STEP_SEC, start + CUT_LEAST_SEC), duration) };
}

// The side put where it was dragged to, or as near as it can be.
export function setCut(cut: Cut, seconds: number): Partial<Cut> {
    if (cut.side === "start") {
        return { start: starts(cut).reduce((best, key) => Math.abs(key - seconds) < Math.abs(best - seconds) ? key : best) };
    }
    const place = seconds > cut.duration - CUT_STEP_SEC / 2 ? cut.duration : Math.round(seconds / CUT_STEP_SEC) * CUT_STEP_SEC;
    return { end: Math.min(Math.max(place, cut.start + CUT_LEAST_SEC), cut.duration) };
}

// The side a touch there takes: the nearer one.
export function cutSide({ start, end }: Cut, seconds: number): CutSide {
    return Math.abs(seconds - start) <= Math.abs(seconds - end) ? "start" : "end";
}

// Nothing is cut off: there would only be a second one.
export function isWhole({ start, end, keys, duration }: Cut): boolean {
    return start <= keys[0] && end >= duration;
}

// "1:28.0", to a tenth.
export function trimTime(seconds: number): string {
    const tenths = Math.round(seconds * 10);
    const pad = (value: number) => String(value).padStart(2, "0");
    const minutes = Math.floor(tenths / 600);
    const rest = `${pad(Math.floor(tenths / 10) % 60)}.${tenths % 10}`;
    return minutes >= 60 ? `${Math.floor(minutes / 60)}:${pad(minutes % 60)}:${rest}` : `${minutes}:${rest}`;
}
