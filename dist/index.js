const manifest = {"name":"Screen Recorder"};
const API_VERSION = 3;
const internalAPIConnection = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit;
if (!internalAPIConnection) {
    throw new Error('[@decky/api]: Failed to connect to the loader as as the loader API was not initialized. This is likely a bug in Decky Loader.');
}
let api;
try {
    api = internalAPIConnection.connect(API_VERSION, manifest.name);
}
catch {
    api = internalAPIConnection.connect(1, manifest.name);
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version 1. Some features may not work.`);
}
if (api._version != API_VERSION) {
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version ${api._version}. Some features may not work.`);
}
const callable = api.callable;
const addEventListener = api.addEventListener;
const removeEventListener = api.removeEventListener;
const toaster = api.toaster;
const openFilePicker = api.openFilePicker;
const definePlugin = (fn) => {
    return (...args) => {
        return fn(...args);
    };
};

// Layer 2: the calls main.py answers, through @decky/api.
const getState = callable("get_state");
const clearError = callable("clear_error");
const remountSaveFolder = callable("remount_save_folder");
const setMethod = callable("set_method");
const setVideoCodec = callable("set_video_codec");
const setHdrGames = callable("set_hdr_games");
const setQuality = callable("set_quality");
const setCustomMbps = callable("set_custom_mbps");
const setHdrPeak = callable("set_hdr_peak");
const setHdrPaperWhite = callable("set_hdr_paper_white");
const setFps = callable("set_fps");
const setMaxHeight = callable("set_max_height");
const setOriginalColors = callable("set_original_colors");
const setColorLabelset = callable("set_color_labelset");
const setAudioCodec = callable("set_audio_codec");
const setAudioKbps = callable("set_audio_kbps");
const setMic = callable("set_mic");
const setMicMode = callable("set_mic_mode");
const setMicMono = callable("set_mic_mono");
const setCloseOnStart = callable("set_close_on_start");
const setSound = callable("set_sound");
const setSavedToast = callable("set_saved_toast");
const setShortcut = callable("set_shortcut");
const setShortcutButtons = callable("set_shortcut_buttons");
const captureShortcut = callable("capture_shortcut");
const cancelShortcutCapture = callable("cancel_shortcut_capture");
const setReplay = callable("set_replay");
const saveReplay = callable("save_replay");
const setReplayGameOnly = callable("set_replay_game_only");
const setReplayAchievements = callable("set_replay_achievements");
const achievementReached = callable("achievement_reached");
const setReplaySeconds = callable("set_replay_seconds");
const setReplayStore = callable("set_replay_store");
const setReplayShortcut = callable("set_replay_shortcut");
const setReplayShortcutButtons = callable("set_replay_shortcut_buttons");
const setHdrScreenshots = callable("set_hdr_screenshots");
const setHdrScreenshotsKeep = callable("set_hdr_screenshots_keep");
const screenshotStarted = callable("screenshot_started");
const screenshotWritten = callable("screenshot_written");
const screenshotFolderProblem = callable("screenshot_folder_problem");
const setTools = callable("set_tools");
const checkUpdate = callable("check_update");
const setUpdateCheck = callable("set_update_check");
const setUpdatePrereleases = callable("set_update_prereleases");
const getUpdateNotes = callable("get_update_notes");
const prepareUpdate = callable("prepare_update");
const handOverUpdate = callable("hand_over_update");
const getLog = callable("get_log");
const startRecording = callable("start");
const stopRecording = callable("stop");
const setOutputDir = callable("set_output_dir");
const listRecordings = callable("list_recordings");
const viewerUsable = callable("viewer_usable");
const startViewer = callable("start_viewer");
const viewerEnded = callable("viewer_ended");
const deleteLeftover = callable("delete_leftover");
const deleteRecording = callable("delete_recording");
const transferRecordings = callable("transfer_recordings");
const trimPoints = callable("trim_points");
const trimRecording = callable("trim_recording");
const cancelTransfer = callable("cancel_transfer");
const listDrives = callable("list_drives");
const mountDrive = callable("mount_drive");
const removableDrives = callable("removable_drives");
const removeDrive = callable("remove_drive");
// The event main.py sends as the state changes (it has the same name).
const STATE_EVENT = "state_changed";
// Decky's API 1 has no events: there, everything is asked for on timers. Where it
// has them, the backend still may not send them (the state's "events"), and what
// is counted on is both (watch.ts).
const eventsHeard = () => typeof addEventListener === "function";
// Listen to state changes, until the function it returns is called.
function listenState(handle) {
    if (!eventsHeard())
        return () => { };
    const listener = addEventListener(STATE_EVENT, handle);
    return () => removeEventListener(STATE_EVENT, listener);
}

// Layer 1: calculations with no Steam, Decky or React in them. Tested by
// tests/js/pure.test.mjs, which runs this file as it is.
// A state with the slider values still on their way to the backend put over its own.
function withPendingPrefs(next, pendingPrefs) {
    if (!next?.prefs || !Object.keys(pendingPrefs).length)
        return next;
    const result = { ...next, prefs: { ...next.prefs, ...pendingPrefs } };
    if ("custom_mbps" in pendingPrefs && next.prefs.quality === "custom") {
        const kbps = pendingPrefs.custom_mbps * 1000;
        result.preview_kbps = { 800: kbps, 1080: kbps };
    }
    return result;
}
// Errors of a recording saved whole all the same: they say why it ended, or that it is in
// another folder.
const SAVED_NOTES = ["slept", "file_limit", "saved_elsewhere"];
// Korean for a Korean locale, English for every other one.
function pickLang(locale) {
    return String(locale).toLowerCase().startsWith("ko") ? "ko" : "en";
}
// The text in the given language, else in English, else the key itself.
function translate(strings, lang, key, values) {
    let text = strings[lang]?.[key] ?? strings.en[key] ?? key;
    for (const [name, value] of Object.entries(values || {})) {
        text = text.replace(`{${name}}`, String(value));
    }
    return text;
}
function formatTime(seconds) {
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const pad = (value) => String(value).padStart(2, "0");
    return hours ? `${hours}:${pad(minutes % 60)}:${pad(seconds % 60)}` : `${pad(minutes)}:${pad(seconds % 60)}`;
}
function mbps(kbps) {
    return String(Math.round(kbps / 100) / 10);
}
function basename(path) {
    return String(path).split("/").pop();
}
// names: what a clip of the instant replay is called, before its method, and what one of
// either kind is that was saved later (main.recover_leftovers). short: for one line of
// the panel, without the seconds, and what a clip was made with or how.
// cut: a part of another one, with its number from the second on. A file saved or copied
// where its name was taken has a number too (transfer_name in main.py), told in brackets.
const LABEL_NAMES = { replay: "Replay", recovered: "Recovered", recoveredReplay: "Recovered Replay", cut: "Trimmed" };
function recordingLabel(item, names = LABEL_NAMES, short = false) {
    // Recording_20261119-042029_kms.mp4 -> 2026-11-19 04:20:29 · KMS
    const match = /^Recording_(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})_(.+?)(_replay)?(?:_(\d+))?(?:(_cut)(?:_(\d+))?(?:_(\d+))?)?\.mp4$/.exec(item.name);
    if (!match)
        return item.name;
    const [, y, mo, d, hh, mm, ss, kind, clip, again, isCut, number, cutAgain] = match;
    const method = { kms: "KMS", pw: "PipeWire", recovered: names.recovered, replay_recovered: names.recoveredReplay }[kind] ?? kind;
    const numbered = (name, taken) => taken && !short ? `${name} (${taken})` : name;
    const made = numbered(short && (clip || kind === "replay_recovered") ? names.replay : clip ? `${names.replay} ${method}` : method, again);
    const cut = isCut ? numbered(`${names.cut}${number ? ` ${number}` : ""}`, cutAgain) : "";
    return `${y}-${mo}-${d} ${hh}:${mm}${short ? "" : `:${ss}`} · ${!cut ? made : short ? cut : `${made} · ${cut}`}`;
}
// A length of time as the text for it: which one, and its values.
function lengthText(seconds) {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return { key: `length.${!m ? "s" : !s ? "m" : "ms"}`, values: { m, s } };
}
// About how much: "46 MB", "1.2 GB".
function aboutSize(bytes) {
    const megabytes = bytes / 1024 ** 2;
    return megabytes < 1000 ? { size: String(Math.round(megabytes)), unit: "MB" } : { size: (megabytes / 1024).toFixed(1), unit: "GB" };
}
function sizeLabel(bytes) {
    return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}
// A recording's size and set frame rate from the backend's meta: "2560×1440 · 60 FPS", and "HDR".
// 59.94 shows as 60, as Steam and the panel do; a missing part is left out.
function videoLabel(info) {
    const parts = [];
    if (info?.width > 0 && info?.height > 0)
        parts.push(`${info.width}×${info.height}`);
    if (info?.fps > 0)
        parts.push(`${Math.round(info.fps)} FPS`);
    if (info?.hdr)
        parts.push("HDR");
    return parts.join(" · ");
}
// The font size at which a text of that width at size loses what it runs over by, in
// quarters of a pixel and with one to spare: widths are told in whole pixels.
function fittingSize(size, width, over, least) {
    if (over <= 0 || width <= 0)
        return size;
    return Math.max(least, Math.floor(size * (width - over - 1) / width * 4) / 4);
}
// The line for a copy, move or cut that runs, as a string key and its values; null
// when none runs. index counts from 1 and stops at total.
function transferLine(view) {
    if (!view?.running)
        return null;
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
function tabsFold(scrollTop, pinnedAt, height) {
    return Math.min(Math.max((scrollTop - pinnedAt) / height, 0), 1);
}
// The record card pinned at the top folds from its full height to one line as the
// panel scrolls, pixel for pixel: how far (0 to 1), and how tall it is then.
function cardFold(scrollTop, full, folded) {
    const room = Math.max(full - folded, 0);
    const fold = room > 0 ? Math.min(Math.max(scrollTop / room, 0), 1) : 0;
    return { fold, height: full - room * fold };
}
// Room to add under a page too short to scroll as far as `needed` (the tabs pinned
// and their names folded): what is missing, from what the scroller would reach
// without the room it has now (`room`), so the room does not feed on itself.
function pageRoom(needed, scrollHeight, clientHeight, room) {
    return Math.max(Math.ceil(needed - (scrollHeight - room - clientHeight)), 0);
}
// Whole rows of so many columns, up to PAGE_SIZE: 100 in three columns left one
// card alone on the last row (99 instead; 96 in six, 98 in seven).
function pageSize(columns) {
    return Math.max(columns, Math.floor(PAGE_SIZE / columns) * columns);
}
function pageCount(total, size = PAGE_SIZE) {
    return Math.max(1, Math.ceil(total / size));
}
// A page that is there: after deletes or a move the last one can be gone.
function clampPage(page, total, size = PAGE_SIZE) {
    return Math.min(Math.max(page, 0), pageCount(total, size) - 1);
}
// The selection with all of page added, or, when all of it was in, taken out;
// the other pages' selection stays.
function togglePage(selected, page) {
    const next = new Set(selected);
    const all = page.length > 0 && page.every((name) => next.has(name));
    for (const name of page) {
        if (all)
            next.delete(name);
        else
            next.add(name);
    }
    return next;
}
// The selected names in the list's order (newest first), leaving out any no
// longer in it.
function selectedNames(items, selected) {
    return items.map((item) => item.name).filter((name) => selected.has(name));
}
// The selection with name added, or taken out when it was in.
function toggleSelected(selected, name) {
    const next = new Set(selected);
    if (next.has(name))
        next.delete(name);
    else
        next.add(name);
    return next;
}
function durationLabel(seconds) {
    if (!(seconds > 0))
        return "";
    const total = Math.round(seconds);
    const pad = (value) => String(value).padStart(2, "0");
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total / 60) % 60;
    return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}
// A log time, "2026-12-15 14:20:05": its day as "today", "yesterday" or itself, and the
// time to the minute. now: the same clock, this device's.
function logTime(time, now) {
    const date = (days) => {
        const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() - days);
        return [day.getFullYear(), day.getMonth() + 1, day.getDate()].map((part) => String(part).padStart(2, "0")).join("-");
    };
    const [day, clock] = time.split(" ");
    return { day: day === date(0) ? "today" : day === date(1) ? "yesterday" : day, clock: clock.slice(0, 5) };
}
// At least this many columns; more on wide screens, while cards stay as wide as
// on Deck (183 px there: three in 573).
const ALBUM_COLUMNS = 3;
const ALBUM_CARD_MIN = 180;
const ALBUM_GAP = 12;
// As many columns as fit cards of Deck's size in a row this wide.
function albumColumns(width) {
    return Math.max(ALBUM_COLUMNS, Math.floor((width + ALBUM_GAP) / (ALBUM_CARD_MIN + ALBUM_GAP)));
}
// The video box's height: the scroller's, less the gaps and the rest of the dialog.
function playerBoxMax(scrollerHeight, gap, frame) {
    return Math.floor(scrollerHeight - 2 * gap - frame);
}
// Wide enough for a box that tall at the screen's shape, within the room there is.
function playerDialogWidth(box, screenWidth, screenHeight, sides, room) {
    return Math.floor(Math.min(box * screenWidth / screenHeight + sides, room));
}
// Full screen: a video the size of the screen is drawn one video pixel per screen
// pixel, at a whole-pixel offset, in CSS px. Steam's page rounds its size up
// (854x534 at 1.5 for Deck's 1280x800), and filling it scaled the video by
// 1281/1280, which blurred every pixel; hence the one pixel of slack. null for any
// other size, which is scaled to fill the screen: a smaller one drawn one to one
// left a black border around it on a larger screen.
const SCREEN_ROUNDING = 1;
function pixelExactBox(videoWidth, videoHeight, pageWidth, pageHeight, ratio) {
    if (!(videoWidth > 0 && videoHeight > 0 && ratio > 0))
        return null;
    const width = Math.floor(pageWidth * ratio);
    const height = Math.floor(pageHeight * ratio);
    const fits = (video, screen) => video <= screen && screen - video <= SCREEN_ROUNDING;
    if (!fits(videoWidth, width) || !fits(videoHeight, height))
        return null;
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
function indexAfterDelete(index, remaining) {
    return remaining > 0 ? Math.min(index, remaining - 1) : -1;
}
function readVarint(bytes, at) {
    let value = 0;
    let scale = 1;
    while (at < bytes.length) {
        const byte = bytes[at++];
        value += (byte & 0x7f) * scale;
        scale *= 128;
        if (!(byte & 0x80))
            break;
    }
    return [value, at];
}
// Top-level varint fields of a protobuf message, by field number.
function readVarintFields(data) {
    const bytes = typeof data === "string" ? Uint8Array.from(atob(data), (c) => c.charCodeAt(0))
        : data instanceof Uint8Array ? data : new Uint8Array(data);
    const fields = {};
    let at = 0;
    while (at < bytes.length) {
        let key;
        [key, at] = readVarint(bytes, at);
        const type = key % 8;
        const field = Math.floor(key / 8);
        if (type === 0) {
            let value;
            [value, at] = readVarint(bytes, at);
            fields[field] = value;
        }
        else if (type === 1)
            at += 8;
        else if (type === 5)
            at += 4;
        else if (type === 2) {
            let length;
            [length, at] = readVarint(bytes, at);
            at += length;
        }
        else
            break;
    }
    return fields;
}
// A damaged stretch of a recording (a capture recovered from a pulled-out drive)
// stops the browser's player for good with a decode error. The player loads the
// file again past the spot: 1 s on, then twice as far each time it fails again
// before getting beyond its last skip, as the browser can go back to a broken
// packet seconds before the point asked for. null: give up and show the error.
const SKIP_TRIES = 5;
function skipPast(at, duration, last) {
    const again = !!last && at <= last.target + 1;
    const tries = again ? last.tries + 1 : 1;
    const target = (again ? Math.max(at, last.target) : at) + 2 ** (tries - 1);
    if (tries > SKIP_TRIES || !Number.isFinite(duration) || target >= duration)
        return null;
    return { target, tries };
}
// A release's notes, as they are on GitHub: English, then a line across and Korean after
// an anchor of its own, with a link to it at the top. Those of one language; all of them
// where there is no such anchor.
const KOREAN_NOTES = '<a name="korean"></a>';
function notesIn(notes, lang) {
    const at = notes.indexOf(KOREAN_NOTES);
    if (at < 0)
        return notes;
    if (lang === "ko")
        return notes.slice(at + KOREAN_NOTES.length);
    return notes.slice(0, at).trimEnd().replace(/\n-{3,}$/, "").replace(/^\s*\[[^\]\n]*\]\(#korean\)/, "");
}
// Pictures only from this plugin's own releases.
const NOTE_IMAGE = /^!\[([^\]]*)\]\((https:\/\/raw\.githubusercontent\.com\/gomburger\/decky-screen-recorder\/v[\w./-]+)\)$/;
// The words of a line: bold is kept, links are their words, pictures and HTML tags none.
function noteParts(line) {
    const words = line.replace(/!\[[^\]]*\]\([^)]*\)/g, "").replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/<[^>]*>/g, "");
    return words.split(/\*\*(.+?)\*\*/).map((text, at) => ({ text: text.replace(/`/g, "").replace(/\\([\\~*_`|[\]<>#-])/g, "$1"), bold: at % 2 === 1 }))
        .filter(({ text }) => text);
}
// As much of Markdown as the notes use: headings, lists of two levels, tables, pictures
// and text, by the line.
function parseNotes(notes) {
    const blocks = [];
    let rows = null;
    for (const line of notes.split("\n")) {
        const text = line.trim();
        if (text.startsWith("|")) {
            const cells = text.replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
            if (cells.every((cell) => /^:?-+:?$/.test(cell)))
                continue;
            if (!rows)
                blocks.push({ kind: "table", rows: rows = [] });
            rows.push(cells.map(noteParts));
            continue;
        }
        rows = null;
        const image = NOTE_IMAGE.exec(text);
        if (image) {
            if (!image[2].includes(".."))
                blocks.push({ kind: "image", url: image[2], alt: image[1] });
            continue;
        }
        if (/^-{3,}$/.test(text))
            continue;
        const heading = /^#+\s+(.*)/.exec(text);
        const item = /^[-*]\s+(.*)/.exec(text);
        const parts = noteParts((heading ?? item)?.[1] ?? text);
        if (!parts.some((part) => part.text.trim()))
            continue;
        if (heading)
            blocks.push({ kind: "heading", parts });
        else if (item)
            blocks.push({ kind: "item", deep: /^\s/.test(line), parts });
        else
            blocks.push({ kind: "text", parts });
    }
    return blocks;
}
// Left and right while a recording, or the part chosen of one, plays.
const SEEK_SECONDS = 5;
const CUT_STEP_SEC = 0.5;
// The shortest there is (main.TRIM_LEAST_SEC).
const CUT_LEAST_SEC = 0.5;
const CLOSE = 1e-6;
// Keyframes are not told to the last digit: two seconds on is the next one.
const KEY_SLACK_SEC = 0.01;
const starts = ({ keys, end }) => keys.filter((key, i) => !i || key <= end - CUT_LEAST_SEC + CLOSE);
// The side moved by that many seconds, by one step at least: to the next keyframe that far,
// or the next half second.
function moveCut(cut, by) {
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
function setCut(cut, seconds) {
    if (cut.side === "start") {
        return { start: starts(cut).reduce((best, key) => Math.abs(key - seconds) < Math.abs(best - seconds) ? key : best) };
    }
    const place = seconds > cut.duration - CUT_STEP_SEC / 2 ? cut.duration : Math.round(seconds / CUT_STEP_SEC) * CUT_STEP_SEC;
    return { end: Math.min(Math.max(place, cut.start + CUT_LEAST_SEC), cut.duration) };
}
// The side a touch there takes: the nearer one.
function cutSide({ start, end }, seconds) {
    return Math.abs(seconds - start) <= Math.abs(seconds - end) ? "start" : "end";
}
// Nothing is cut off: there would only be a second one.
function isWhole({ start, end, keys, duration }) {
    return start <= keys[0] && end >= duration;
}
// "1:28.0", to a tenth.
function trimTime(seconds) {
    const tenths = Math.round(seconds * 10);
    const pad = (value) => String(value).padStart(2, "0");
    const minutes = Math.floor(tenths / 600);
    const rest = `${pad(Math.floor(tenths / 10) % 60)}.${tenths % 10}`;
    return minutes >= 60 ? `${Math.floor(minutes / 60)}:${pad(minutes % 60)}:${rest}` : `${minutes}:${rest}`;
}

// Layer 3: where the plugin reaches into Steam beyond Decky's public API, and what
// happens when a Steam update breaks each: the place to look first after one.
// Functions named without a module are here.
//
// SteamClient and Steam's globals
// - SteamClient.System.RegisterForSettingsChanges, with protobuf field 38
//   (display_colorgamut_labelset) read by hand (watchDisplaySettings): nothing is
//   reported, and the backend picks Native from the display's EDID, else the Deck model.
// - LocalizationManager.m_rgLocalesToUse (steamLocale): the browser's language, else English.
// - settingsStore.m_ClientSettings.gamescope_hdr_enabled (steamHdrEnabled, panel.ts):
//   the HDR brightness options show with Steam's HDR off too, as before.
// - Navigation.Navigate("/settings/gamerecording"), CloseSideMenus
//   (openSteamRecordingSettings, panel.ts, watch.ts, test-pattern.ts):
//   the page does not open, or the Quick Access menu stays open.
// - settingsStore.m_ClientSettings.gamerecording_background_mode (steamRecordingOff):
//   STEAM + A is warned about with Steam's own recording off too.
// - settingsStore.m_ClientSettings.save_uncompressed_screenshots and screenshots_path
//   (steamScreenshots), and the function that sets one of Steam's settings, found with
//   DFL.findVar by the SteamClient.Settings.SetSetting in it (setSteamSetting): the
//   panel does not show the options for screenshots.
// - SteamClient.GameSessions.RegisterForScreenshotNotification (watchScreenshots): the
//   choice for HDR games' screenshots does not show, and none are saved.
// - SteamClient.GameSessions.RegisterForAchievementNotification (watchAchievements): the
//   toggle for them does not show, and no replay is saved of one.
// - The store behind Steam's menus' background blur (SetForceSuppressBlur), a variable
//   inside one of Steam's modules, found with DFL.findVar (holdMenuBlur): the game is
//   blurred behind the Steam menu on Deck's screen, so gamescope composites meanwhile
//   and the recording goes on as the colors option says.
// - /sounds/recording_start.wav, recording_stop.wav and recording_highlight.wav on
//   steamloopback.host (playRecordingSound): recordings start and stop, and the replay is
//   saved, in silence.
// - SteamUIStore.GamepadUIAudio.PlayNavSound (playTabSound): L1 and R1 change the
//   panel's tab in silence.
// - SteamClient.Input's RegisterForControllerAnalogInputMessages, and
//   EnableControllerAnalogInputMessages, which Steam's own keyboard turns on and off
//   (onStickScroll): the right stick does not scroll the release notes.
// - The header's component, found with DFL.findVar by its quickAccessHeader prop, the
//   battery in what it draws, by its neverShowBatteryPercent, and React's fibers of the
//   headers already up (addHeaderIcon): no recording icon in the header.
// - FocusNavController.m_rgGamepadInputSources, and OnSystemButtonPress of the one that
//   hears STEAM and Quick Access (holdSystemButtons): a recording shortcut with STEAM
//   in it also opens the Steam menu.
// - SteamUIStore.RunningApps (shortcutRuns), and the main window's m_history and
//   Navigation.NavigateBack (runShortcut): a shortcut still running is not waited for, or
//   the library's page of the HDR player's shortcut is there once it is closed.
// - Navigation.NavigateToExternalWeb (update.ts): the release's page does not open.
// - SteamClient.Apps' shortcuts (AddShortcut, SetShortcut..., RegisterForAppDetails, RunGame,
//   RemoveShortcut), GameSessions.RegisterForAppLifetimeNotifications and appStore
//   (addShortcut, runShortcut, removeShortcut): an HDR recording is not shown in HDR, which
//   a toast tells, or its shortcut stays in the library.
// - collectionStore.SetAppsAsHidden and BIsHidden (hideShortcut): its shortcut is made for
//   each one watched, and removed again after.
// - /steaminputglyphs/*.svg on steamloopback.host (ButtonGlyph in shared.ts): the
//   shortcut's buttons, and L1 and R1 beside the panel's tabs, show by name.
//
// Steam's focus and React internals
// - The __reactFiber$ key down to the context that holds an element's navigation node,
//   and its BTakeFocus (takeSteamFocus): a plain browser focus, which Steam follows
//   only where the browser did not have it there already.
//
// Steam's DOM
// - The dialog around the player and the list: its scrolling ancestor and the
//   DialogContent class, 660 px wide (fitPlayerDialog, fitDialogHeight,
//   narrowDialog): Steam's own size and padding, and half the screen for the release notes.
// - .deckyFilePicker and .Panel in Decky's folder picker (fitFilePicker): the picker
//   keeps its height, and on Deck's screen its top and bottom may be cut off.
// - findSP()'s page (guardOpenEcho in focus.ts; panel.ts; test-pattern.ts;
//   fitFilePicker): none, and echoed presses are not dropped, the picker is not
//   resized, and the test pattern is drawn in this plugin's own window.
// - vgp_onok and vgp_oncancel DOM events (guardOpenEcho, dropEchoedBack in focus.ts):
//   an echoed A may choose in a menu just opened, an echoed B may leave the panel.
// - What a slider is made of, [role="slider"], .SliderControl, .SliderTrack and .SliderHandle
//   (STORE_STYLE in replay.ts), and a dropdown's button, [role="combobox"] (MENU_STYLE in
//   panel.ts): the storage slider has no colors, and dropdowns look as Steam's own.
// - The vgp_onbuttondown DOM event on the panel (useTab in tabs.ts): L1 and R1 do not
//   change its tab.
// - The vgp_ DOM events on a modal's page (holdGamepad): the buttons pressed to choose
//   the shortcut also work in its modal.
// - visibilitychange on that page (focusOnceShown in focus.ts, panel.ts): focus is not
//   handed back after a menu, and the record button's guard counts from mount only.
// - The Quick Access scroller, found by its overflow style, and .gpfocus
//   (findScroller, resetPanelScroll in focus.ts; panel.ts): the panel may open
//   scrolled, and the record card and the tabs are not pinned or folded.
//
// Decky beyond @decky/api
// - DeckyBackend.call("utilities/install_plugin") (installThroughDecky), what Decky's own
//   store calls: the new version's zip goes to the Downloads folder to be installed by hand.
// - DeckyPluginLoader.deckyState's activePlugin and closeActivePlugin (closePluginPage):
//   after an update the panel stays as the old version drew it until Back is pressed.
//
// @decky/ui props its types do not list
// - Focusable's onButtonUp (trim.ts): L1 or R1 pressed once goes on to the recording's end.
// - Focusable's scrollIntoViewWhenChildFocused and fnScrollIntoViewHandler (TopGroup
//   in focus.ts): Steam's own scrolling, which may leave the status card cut off.

// The sounds of Steam's own recording, loaded with the plugin so that a press is
// answered at once (loadRecordingSounds).
const sounds = {};
function loadRecordingSounds() {
    for (const name of ["start", "stop", "highlight"]) {
        sounds[name] = new Audio(`https://steamloopback.host/sounds/recording_${name}.wav`);
        sounds[name].preload = "auto";
    }
}
function playRecordingSound(name) {
    const sound = sounds[name];
    if (!sound)
        return;
    sound.currentTime = 0;
    sound.play().catch(() => { });
}
// The sound of Steam's own tabs as L1 or R1 changes them, or finds no more that way;
// Steam plays none with its interface sounds off. By ESteamUISound's numbers.
function playTabSound(changed) {
    try {
        window.SteamUIStore?.GamepadUIAudio?.PlayNavSound?.(changed ? 20 : 25);
    }
    catch {
        // Steam changed: no sound.
    }
}
// The right stick, until the function this returns is called: moved is told how far it
// scrolls since the last time, down as more than 0, by Steam's count (about 4500 a second
// pushed all the way). Steam tells how far in all, some 500 times a second, and only while
// it is asked to; that goes on changing untold while the stick is let go. Steam counts who
// asks, and tells below 0 too: each true needs its one false, and no more.
const STICK_SCROLL = 47; // GAMEPAD_ANALOG_SCROLL
const STICK_LET_GO_MS = 100;
function onStickScroll(moved) {
    let registration, from, heard = 0, by;
    try {
        const input = SteamClient.Input;
        registration = input.RegisterForControllerAnalogInputMessages((pad, what, _down, _x, y) => {
            if (what !== STICK_SCROLL)
                return;
            const now = Date.now();
            if (pad === by && now - heard < STICK_LET_GO_MS)
                moved(y - from);
            [by, from, heard] = [pad, y, now];
        });
        input.EnableControllerAnalogInputMessages(true);
        return () => {
            registration.unregister();
            input.EnableControllerAnalogInputMessages(false);
        };
    }
    catch {
        // Steam changed: the stick does nothing.
        registration?.unregister();
        return () => { };
    }
}
// Decky's window for installing a plugin: asks, takes the old version out and puts this
// one in, checking its hash. Fails where Decky cannot be asked. 2: as an update.
const DECKY_UPDATE = 2;
async function installThroughDecky({ path, name, version, sha256 }) {
    await window.DeckyBackend.call("utilities/install_plugin", `file://${path}`, name, version, sha256, DECKY_UPDATE);
}
// Back to Decky's plugin list, if the page that is open is this plugin's: Decky goes on
// showing the one of the version that was taken out.
function closePluginPage(name) {
    try {
        const state = window.DeckyPluginLoader?.deckyState;
        if (state?.publicState().activePlugin?.name === name)
            state.closeActivePlugin();
    }
    catch {
        // Decky changed: the page stays until it is left.
    }
}
function steamLocale() {
    return window.LocalizationManager?.m_rgLocalesToUse?.[0] || navigator.language || "en";
}
// Steam's "Enable HDR" toggle in the display settings; undefined when unreadable.
function steamHdrEnabled() {
    const value = window.settingsStore?.m_ClientSettings?.gamescope_hdr_enabled;
    return typeof value === "boolean" ? value : undefined;
}
// Whether Steam's own recording is off, when its shortcut does nothing; false too when
// that cannot be read.
function steamRecordingOff() {
    return window.settingsStore?.m_ClientSettings?.gamerecording_background_mode === 0;
}
// Steam's own options for screenshots that its settings leave out in game mode: whether a
// copy of each goes to a folder, and that folder ("" where it cannot be read).
function steamScreenshots() {
    const { save_uncompressed_screenshots: copies, screenshots_path: folder } = window.settingsStore?.m_ClientSettings ?? {};
    return { copies: typeof copies === "boolean" ? copies : undefined, folder: typeof folder === "string" ? folder : "" };
}
// Steam's (name, value), which its settings pages use; null where there is none. Looked
// for once: among all that Steam has, that takes some milliseconds.
let settingSetter;
function steamSetter() {
    if (settingSetter === undefined) {
        try {
            settingSetter = window.DFL?.findVar?.((value) => typeof value === "function" && value.length === 2
                && Function.prototype.toString.call(value).includes("SteamClient.Settings.SetSetting(")) ?? null;
        }
        catch {
            settingSetter = null;
        }
    }
    return settingSetter;
}
const canSetSteamSettings = () => !!steamSetter();
// Resolves once settingsStore has it.
async function setSteamSetting(name, value) {
    await steamSetter()?.(name, value);
}
const screenshotsHeard = () => typeof window.SteamClient?.GameSessions?.RegisterForScreenshotNotification === "function";
// Each screenshot Steam takes, until the function this returns is called: begun as it
// starts, written once it is saved, with the name its copy in the folder has.
function watchScreenshots(begun, written) {
    if (!screenshotsHeard())
        return () => { };
    const registration = SteamClient.GameSessions.RegisterForScreenshotNotification((told) => {
        if (told?.strOperation === "started")
            begun();
        else if (told?.strOperation === "written") {
            const { strGameID: game, strUrl: url } = told.details ?? {};
            written(`${game}_${String(url).split("?")[0].split("/").pop()}`);
        }
    });
    return () => registration?.unregister?.();
}
const achievementsHeard = () => typeof window.SteamClient?.GameSessions?.RegisterForAchievementNotification === "function";
// Each achievement reached in a game, until the function this returns is called. Steam
// tells of progress toward one the same way, not achieved yet.
function watchAchievements(reached) {
    if (!achievementsHeard())
        return () => { };
    const registration = SteamClient.GameSessions.RegisterForAchievementNotification((told) => {
        if (told?.unAppID && told.achievement?.bAchieved)
            reached();
    });
    return () => registration?.unregister?.();
}
function openSteamRecordingSettings() {
    DFL.Navigation?.CloseSideMenus?.();
    DFL.Navigation?.Navigate?.("/settings/gamerecording");
}
// Keep the controls from this page, until the function it returns is called.
const GAMEPAD_EVENTS = ["vgp_onbuttondown", "vgp_onbuttonup", "vgp_onok", "vgp_oncancel"];
function holdGamepad(page) {
    const drop = (event) => {
        event.stopPropagation();
        event.preventDefault();
    };
    GAMEPAD_EVENTS.forEach((name) => page.addEventListener(name, drop, true));
    return () => GAMEPAD_EVENTS.forEach((name) => page.removeEventListener(name, drop, true));
}
// Give focus the way the controller would, through the navigation node Steam keeps
// for the element, which its Focusable hands down as a context. Steam hears of a
// browser focus only as it changes: where the two had come apart, L1 and R1 showed
// the next tab and left the focus on the last one (2026-12-15).
const NODE_LEVELS = 30;
const FOCUS_FROM_APPLICATION = 2;
function takeSteamFocus(element) {
    const target = element?.querySelector?.("button, [tabindex]") ?? element;
    if (!target)
        return;
    const fiberKey = Object.keys(target).find((key) => key.startsWith("__reactFiber$"));
    for (let fiber = fiberKey ? target[fiberKey] : null, level = 0; fiber && level < NODE_LEVELS; fiber = fiber.return, level++) {
        const node = fiber.memoizedProps?.value;
        if (typeof node?.BTakeFocus !== "function")
            continue;
        if (node.BTakeFocus(FOCUS_FROM_APPLICATION))
            return;
        break;
    }
    target.focus?.();
}
const SHORTCUT_SET_MS = 1000;
// A shortcut in Steam's library that runs nothing yet; its app id.
async function addShortcut(name) {
    const app = Number(await SteamClient.Apps.AddShortcut(name, "/usr/bin/true", "", ""));
    if (!app)
        throw new Error("Steam made no shortcut");
    SteamClient.Apps.SetShortcutName(app, name);
    // Until then it cannot be hidden, nor told from another's.
    for (const until = Date.now() + SHORTCUT_SET_MS; !hasShortcut(app, name) && Date.now() < until;)
        await new Promise((done) => setTimeout(done, 20));
    return app;
}
// Whether the library has it. Only one of that name: the id may be another's by now.
function hasShortcut(app, name) {
    return window.appStore?.GetAppOverviewByAppID?.(app)?.display_name === name;
}
function shortcutRuns(app) {
    return !!window.SteamUIStore?.RunningApps?.some?.((running) => running.appid === app);
}
// Into the library's Hidden, and so out of Home's recent games too. Steam keeps that on this
// device alone, as for any shortcut.
function hideShortcut(app) {
    try {
        if (!shortcutHidden(app))
            window.collectionStore?.SetAppsAsHidden?.([app], true);
    }
    catch {
        // It runs all the same, and is not kept.
    }
}
function shortcutHidden(app) {
    return window.collectionStore?.BIsHidden?.(app) === true;
}
// Takes it out again; false where that is for later, as Steam does not know it yet or it
// still runs.
function removeShortcut(app, name) {
    if (!window.appStore?.GetAppOverviewByAppID?.(app) || shortcutRuns(app))
        return false;
    if (hasShortcut(app, name)) {
        // Steam would keep its number in there.
        if (shortcutHidden(app))
            window.collectionStore.SetAppsAsHidden([app], false);
        SteamClient.Apps.RemoveShortcut(app);
    }
    return true;
}
const SHORTCUT_START_MS = 15000;
// Runs a command as that shortcut, and resolves once it has ended. starting: called right
// before. Steam goes to the shortcut's page to run it, which is left as soon as it is there:
// it would come up afterwards, or once a game under this ends.
async function runShortcut(app, name, exe, options, starting) {
    let details = null;
    await new Promise((done) => {
        const timer = setTimeout(done, SHORTCUT_SET_MS);
        details = SteamClient.Apps.RegisterForAppDetails(app, (now) => {
            if (now?.strShortcutLaunchOptions !== options || now.strDisplayName !== name)
                return;
            clearTimeout(timer);
            done();
        });
        SteamClient.Apps.SetShortcutExe(app, `"${exe}"`);
        SteamClient.Apps.SetShortcutLaunchOptions(app, options);
    });
    details?.unregister?.();
    const game = String((BigInt(app) << 32n) | 0x02000000n);
    let sessions = null;
    let leaving = 0;
    const leave = () => {
        const page = window.SteamUIStore?.WindowStore?.GamepadUIMainWindowInstance?.m_history?.location?.pathname;
        if (!page?.startsWith?.(`/library/app/${app}`))
            return;
        clearInterval(leaving);
        DFL.Navigation?.NavigateBack?.();
    };
    try {
        await new Promise((done, fail) => {
            const timer = setTimeout(() => {
                SteamClient.Apps.TerminateApp(game, false);
                fail(new Error("Steam did not start it"));
            }, SHORTCUT_START_MS);
            sessions = SteamClient.GameSessions.RegisterForAppLifetimeNotifications((told) => {
                if (told?.unAppID !== app)
                    return;
                clearTimeout(timer);
                if (!told.bRunning)
                    done();
            });
            starting();
            leaving = setInterval(leave, 20);
            SteamClient.Apps.RunGame(game, "", -1, 100);
        });
    }
    finally {
        sessions?.unregister?.();
        clearInterval(leaving);
        leave();
    }
}
// Decky's folder picker is taller than game mode's screen (file list fixed at
// 320 px, 560 px in all for 534): the path bar and "use this folder" were cut off.
// While it is open from here, drop the modal's outer padding and shorten the list
// by what still overflows (measured 2026-11-19: list 210 px, nothing cut off).
const PICKER_FIT_ID = "screen-recorder-fit-list";
// An attribute, not a class: Steam rewrites the list's class when focus enters
// it ("gpfocuswithin"), which dropped a class and let the window grow again.
const PICKER_FIT_ATTR = "data-screen-recorder-fit";
const PICKER_WAIT_MS = 3000;
function fitFilePicker(promise) {
    const page = DFL.findSP?.()?.window?.document;
    if (!page)
        return promise;
    const started = Date.now();
    const timer = setInterval(() => {
        const picker = page.querySelector(".deckyFilePicker");
        const list = picker && [...picker.querySelectorAll(".Panel")]
            .find((element) => page.defaultView.getComputedStyle(element).overflowY === "scroll");
        if (!list) {
            if (Date.now() - started > PICKER_WAIT_MS)
                clearInterval(timer);
            return;
        }
        clearInterval(timer);
        let scroller = picker;
        while (scroller && page.defaultView.getComputedStyle(scroller).overflowY !== "auto")
            scroller = scroller.parentElement;
        if (!scroller)
            return;
        scroller.style.paddingTop = "0px";
        scroller.style.paddingBottom = "0px";
        const over = scroller.scrollHeight - scroller.clientHeight;
        if (over <= 0)
            return;
        // !important wins over the list's own inline height (60vh).
        let style = page.getElementById(PICKER_FIT_ID);
        if (!style) {
            style = page.createElement("style");
            style.id = PICKER_FIT_ID;
            page.head.appendChild(style);
        }
        const height = Math.max(Math.floor(list.getBoundingClientRect().height - over - 2), 120);
        style.textContent = `[${PICKER_FIT_ATTR}] { height: ${height}px !important; }`;
        list.setAttribute(PICKER_FIT_ATTR, "");
    }, 100);
    const stop = () => clearInterval(timer);
    return promise.finally ? promise.finally(stop) : promise;
}
// Space kept between the player dialog and Steam's top and bottom bars.
const PLAYER_GAP = 12;
// And within the player's dialog above and below, where Steam leaves 24 px: the video has the rest.
const PLAYER_PADDING = 12;
// Height of the player's dialog outside its video box, as the player last
// measured it (95 px on Deck, about 12 more at 1500x844). The album takes the player's width
// from it, so both are as wide even before the player has opened.
let playerFrame = 107;
// A short modal (the player's options, the drives, the shortcut's) narrower than Steam's 660 px, until the
// function it returns puts the width back.
function narrowDialog(inner, width) {
    let dialog = inner;
    while (dialog && !dialog.classList?.contains("DialogContent"))
        dialog = dialog.parentElement;
    if (!dialog)
        return undefined;
    const saved = dialog.style.width;
    dialog.style.width = `${width}px`;
    return () => { dialog.style.width = saved; };
}
// Steam's dialog is 660 px wide whatever the screen, which left a tall, narrow
// video box on wide, low-scale screens (1500x844 at 1920x1080: a 573x623 box).
// Widens the dialog holding `inner` until a video box can take the full height
// between Steam's bars at the screen's shape, within the scroller; never
// narrows it. Also brings the dialog to PLAYER_GAP from the bars: Steam pads its
// scroller by 24 px top and bottom, which kept the box 48 px short on Deck.
// `frameOf(dialog)` measures the dialog outside the video box; without it, the
// player's last measure is used. Returns the box's height and an undo, or null.
// Called from a layout effect, so the wider dialog is the first one painted.
// Fitted again, and told to `onFit`, whenever the scroller's height changes: opened
// over a game, the dialog comes before Steam's bottom bar, and the scroller was 534 px
// tall when measured and 492 px once the bar was in (measured 2026-12-15), which left
// the player 42 px too tall and its bottom under the bar.
function fitPlayerDialog(inner, frameOf, onFit) {
    let scroller = inner;
    while (scroller && scroller.ownerDocument.defaultView.getComputedStyle(scroller).overflowY !== "auto") {
        scroller = scroller.parentElement;
    }
    if (!scroller)
        return null;
    let dialog = inner;
    while (dialog && dialog !== scroller && !dialog.classList.contains("DialogContent")) {
        dialog = dialog.parentElement;
    }
    const saved = [scroller.style.paddingTop, scroller.style.paddingBottom];
    scroller.style.paddingTop = `${PLAYER_GAP}px`;
    scroller.style.paddingBottom = `${PLAYER_GAP}px`;
    const savedWidth = dialog && dialog !== scroller ? dialog.style.width : null;
    const savedPadding = savedWidth !== null && frameOf ? [dialog.style.paddingTop, dialog.style.paddingBottom] : null;
    if (savedPadding)
        dialog.style.paddingTop = dialog.style.paddingBottom = `${PLAYER_PADDING}px`;
    const view = scroller.ownerDocument.defaultView;
    let height = -1;
    const fit = () => {
        height = scroller.clientHeight;
        if (savedWidth === null)
            return 0;
        // From Steam's own width each time, so a shorter scroller narrows it again.
        dialog.style.width = savedWidth;
        // offset sizes: unaffected by the dialog's opening animation, if any.
        const frame = frameOf ? frameOf(dialog) : playerFrame;
        if (frameOf)
            playerFrame = frame;
        // The scroller spans the space between Steam's bars. A fixed share of
        // the screen let the dialog run 13 px under the bottom bar at 1500x844.
        const box = playerBoxMax(height, PLAYER_GAP, frame);
        const style = view.getComputedStyle(scroller);
        const room = scroller.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const now = dialog.offsetWidth;
        const sides = now - inner.offsetWidth;
        const width = playerDialogWidth(box, view.innerWidth, view.innerHeight, sides, room);
        if (width > now)
            dialog.style.width = `${width}px`;
        return box;
    };
    const box = fit();
    // Only a change of height: a width set here must not set it off again.
    const Observer = view.ResizeObserver;
    const observer = onFit && Observer ? new Observer(() => {
        if (scroller.clientHeight !== height)
            onFit(fit());
    }) : null;
    observer?.observe(scroller);
    return {
        box,
        restore: () => {
            observer?.disconnect();
            [scroller.style.paddingTop, scroller.style.paddingBottom] = saved;
            if (savedWidth !== null)
                dialog.style.width = savedWidth;
            if (savedPadding)
                [dialog.style.paddingTop, dialog.style.paddingBottom] = savedPadding;
        },
    };
}
// Lets `part`, which scrolls, be as tall as makes its dialog the height of the player's,
// and keeps it so while the rest of the dialog or the scroller changes, until the function
// it returns is called.
function fitDialogHeight(part) {
    const dialog = part.closest(".DialogContent");
    const view = part.ownerDocument.defaultView;
    let scroller = dialog?.parentElement;
    while (scroller && view.getComputedStyle(scroller).overflowY !== "auto")
        scroller = scroller.parentElement;
    if (!scroller)
        return undefined;
    const saved = [scroller.style.paddingTop, scroller.style.paddingBottom];
    scroller.style.paddingTop = scroller.style.paddingBottom = `${PLAYER_GAP}px`;
    const fit = () => {
        // 1: the parts of a pixel these leave out, which would have the scroller scroll.
        const rest = dialog.offsetHeight - part.offsetHeight + 1;
        part.style.maxHeight = `${scroller.clientHeight - 2 * PLAYER_GAP - rest}px`;
    };
    fit();
    const observer = new view.ResizeObserver(fit);
    observer.observe(scroller);
    observer.observe(dialog);
    return () => {
        observer.disconnect();
        [scroller.style.paddingTop, scroller.style.paddingBottom] = saved;
    };
}
// Keeps Steam from answering its own two buttons, STEAM and Quick Access, while the
// recording shortcut is held: STEAM opens the menu as it is let go, unless the buttons
// pressed with it did something in Steam. That comes about when the backend tells of
// the letting go, so a moment longer. And never for long, should that not be told.
const SYSTEM_BUTTONS_ECHO_MS = 300;
const SYSTEM_BUTTONS_LIMIT_MS = 5000;
let systemButtonsHeld = false;
let systemButtonsTimer = null;
let systemButtonsSource = null;
function freeSystemButtons() {
    clearTimeout(systemButtonsTimer);
    if (systemButtonsSource)
        delete systemButtonsSource.OnSystemButtonPress;
    systemButtonsSource = null;
    systemButtonsHeld = false;
}
function holdSystemButtons(hold) {
    if (hold === systemButtonsHeld)
        return;
    systemButtonsHeld = hold;
    clearTimeout(systemButtonsTimer);
    systemButtonsTimer = setTimeout(freeSystemButtons, hold ? SYSTEM_BUTTONS_LIMIT_MS : SYSTEM_BUTTONS_ECHO_MS);
    if (!hold || systemButtonsSource)
        return;
    const source = window.FocusNavController?.m_rgGamepadInputSources
        ?.find?.((each) => typeof each?.OnSystemButtonPress === "function");
    if (!source)
        return;
    source.OnSystemButtonPress = () => { };
    systemButtonsSource = source;
}
// Keeps Steam's menu from blurring the game behind it, as Steam itself does on
// external displays: gamescope composites the screen for that blur, which puts the
// display's colors into a recording of its planes. What Steam asks for meanwhile,
// as when the display changes, is kept for when the hold ends.
let menuBlurHeld = false;
let releaseMenuBlur = null;
function holdMenuBlur(hold) {
    if (hold === menuBlurHeld)
        return;
    menuBlurHeld = hold;
    try {
        if (!hold) {
            releaseMenuBlur?.();
            releaseMenuBlur = null;
            return;
        }
        const store = window.DFL?.findVar?.((value) => typeof value?.SetForceSuppressBlur === "function"
            && typeof value.m_bForceSuppressBlur === "boolean");
        if (!store)
            return;
        let wanted = store.m_bForceSuppressBlur;
        store.SetForceSuppressBlur(true);
        store.SetForceSuppressBlur = (suppress) => { wanted = suppress; };
        releaseMenuBlur = () => {
            delete store.SetForceSuppressBlur;
            store.SetForceSuppressBlur(wanted);
        };
    }
    catch {
        // Steam changed: its menu blurs the game as ever.
    }
}
// The element in what a component drew whose own component's source has text.
function drawnBy(node, text) {
    if (Array.isArray(node)) {
        for (const child of node) {
            const found = drawnBy(child, text);
            if (found)
                return found;
        }
        return null;
    }
    if (!node?.props)
        return null;
    if (typeof node.type === "function" && String(node.type).includes(text))
        return node;
    return drawnBy(node.props.children, text);
}
// node with the element found put in place of it, and what is around it made anew.
function replaced(node, found, by) {
    if (node === found)
        return by;
    if (Array.isArray(node))
        return node.map((child) => replaced(child, found, by));
    if (!node?.props?.children)
        return node;
    const children = replaced(node.props.children, found, by);
    return { ...node, props: { ...node.props, children } };
}
// Draws icon in Steam's header, left of the battery, where Steam's own recording icon
// is too: on its pages, and over a game with the Steam or the Quick Access menu open.
// Returns what takes it out again.
function addHeaderIcon(icon) {
    try {
        const header = window.DFL?.findVar?.((value) => !!value?.$$typeof && typeof value.type === "function"
            && String(value.type).includes("quickAccessHeader"));
        if (!header)
            return () => { };
        const original = header.type;
        const patched = (props) => {
            const drawn = original(props);
            try {
                const battery = drawnBy(drawn, "neverShowBatteryPercent");
                return battery ? replaced(drawn, battery, SP_REACT.createElement(SP_REACT.Fragment, { key: battery.key }, icon, battery)) : drawn;
            }
            catch {
                return drawn;
            }
        };
        patched.toString = () => String(original); // still found by what it says
        // The headers already up keep the function they were first drawn with; they take
        // the other the next time they are drawn.
        const swap = (from, to) => {
            if (header.type !== from)
                return; // another plugin's by now, which calls ours
            header.type = to;
            const left = [DFL.getReactRoot(document.getElementById("root"))];
            while (left.length) {
                const fiber = left.pop();
                if (!fiber)
                    continue;
                for (const side of [fiber, fiber.alternate]) {
                    if (side?.elementType === header && side.type === from)
                        side.type = to;
                }
                left.push(fiber.sibling, fiber.child);
            }
        };
        const safely = (from, to) => {
            try {
                swap(from, to);
            }
            catch {
                // No fibers to read: only headers made from here on change.
            }
        };
        safely(original, patched);
        return () => safely(patched, original);
    }
    catch {
        // Steam changed: its header stays as it is.
        return () => { };
    }
}
// Steam's system settings arrive as a serialized CMsgSystemManagerSettings.
// Field 38 is display_colorgamut_labelset: which end of the color vibrancy
// slider is Native. The backend reads that from the display's EDID first and
// uses this only without one. Settings updates may carry only the changed fields.
const LABELSET_FIELD = 38;
let settingsRegistration = null;
let sentLabelset = null;
function unwatchDisplaySettings() {
    settingsRegistration?.unregister?.();
    settingsRegistration = null;
}
function watchDisplaySettings() {
    try {
        settingsRegistration = SteamClient.System.RegisterForSettingsChanges((data) => {
            try {
                const labelset = readVarintFields(data)[LABELSET_FIELD];
                if (labelset === undefined || labelset === sentLabelset)
                    return;
                sentLabelset = labelset;
                setColorLabelset(labelset).catch(() => { });
            }
            catch {
                // An unreadable message leaves the Steam Deck model fallback in place.
            }
        });
    }
    catch {
        settingsRegistration = null;
    }
}

// Layer 1: the plugin's text, by language.
const STRINGS = {
    en: {
        "status.loading": "Loading…",
        "status.idle": "Ready",
        "status.starting": "Starting…",
        "status.saving": "Saving…",
        "action.start": "Start Recording",
        "close_on_start": "Close Menu on Start",
        "sounds": "Recording Sounds",
        "sounds.note": "The start sound may be heard in the video",
        "sounds.start": "Start",
        "sounds.stop": "Stop",
        "sounds.replay": "Replay",
        "saved_toast": "Saved Notification",
        "saved_toast.note": "Shows a notification when a recording is saved. Errors are always shown",
        "shortcut": "Recording Shortcut",
        "shortcut.note": "Starts and stops recording with two buttons. Hold {steam} or {qam} first to keep the game from getting them",
        "shortcut.title": "Recording Shortcut",
        "shortcut.first": "Button 1",
        "shortcut.second": "Button 2",
        "shortcut.press": "Press to Set",
        "shortcut.waiting": "Waiting…",
        "shortcut.reset": "Reset",
        "shortcut.two": "Press two buttons together, then let go",
        "shortcut.game": "Without {steam} or {qam} held first, the game gets these presses too: pick buttons it does not use",
        "shortcut.other.steam": "The Xbox, PS or HOME button is {steam}",
        "shortcut.other.missing": "Not for controllers without {buttons}",
        "shortcut.same": "The same as the recording shortcut",
        "shortcut.same.replay": "The same as the replay save shortcut",
        "shortcut.save": "Save",
        "shortcut.cancel": "Cancel",
        "shortcut.steam": "Overlaps with Steam: {use}",
        "shortcut.steam.quit": "force quits the game when held",
        "shortcut.steam.keyboard": "opens the keyboard",
        "shortcut.steam.record": "starts and stops Steam's own recording",
        "shortcut.steam.marker": "adds a marker to Steam's recording",
        "shortcut.steam.clip": "saves a clip of Steam's recording",
        "shortcut.steam.screenshot": "takes a screenshot",
        "shortcut.steam.magnifier": "turns on the magnifier",
        "shortcut.steam.reader": "turns the screen reader on or off",
        "shortcut.steam.click": "clicks the mouse",
        "shortcut.steam.key": "presses a key",
        "shortcut.warn.title": "Used by Steam's Recording",
        "shortcut.warn": "{buttons} also starts and stops Steam's own recording, so both could record at once. To use it here, turn off Game Recording in Steam's settings",
        "shortcut.warn.open": "Open Game Recording Settings",
        "shortcut.warn.ignore": "Ignore",
        "button.up": "D-pad ↑",
        "button.down": "D-pad ↓",
        "button.left": "D-pad ←",
        "button.right": "D-pad →",
        "button.menu": "Menu (☰)",
        "button.view": "View (⧉)",
        "button.qam": "Quick Access (⋯)",
        "action.stop": "Stop and Save",
        "tab.display": "Display",
        "tab.audio": "Audio",
        "tab.options": "Settings",
        "tab.replay": "Replay",
        "tab.saved": "Saved",
        "method": "Capture Method",
        "method.kms": "KMS",
        "method.pw": "PipeWire",
        "method.kms.note": "Everything on screen, including the mouse cursor and overlays",
        "method.pw.note": "Game, Steam UI, Quick Access menu and notifications",
        "original.label": "Keep Original Colors",
        "original.auto": "Auto",
        "original.always": "Always",
        "original.off": "Off",
        "original.note.auto": "Records games in their original colors. Your screen's colors change only while a screen effect or scaling needs it, and the recording's colors may be off for a moment as that starts",
        "original.note.always": "Always records games in their original colors",
        "original.note.off": "Never changes your screen's colors. Games still record in their original colors, but display settings such as color vibrancy and night mode show in the recording while some screen effects or scaling are in use",
        "original.screen.oled": "Your screen may look more vivid and show panel unevenness while recording",
        "original.screen.oled.plain": "Your screen may show panel unevenness while recording",
        "original.screen.vivid": "Your screen may look more vivid while recording",
        "original.screen.pale": "Your screen may look paler while recording",
        "original.replay": "While only a replay is recorded, it works like Auto",
        "hdr.external": "HDR10 display",
        "hdr.external_sdr": "HDR10 display",
        "video.codec": "Video Codec",
        "video.codec.h264": "H.264",
        "video.codec.hevc": "HEVC",
        "video.note.hevc": "Smaller files at the same quality. Older devices and some video editors may not open them",
        "quality": "Quality",
        "preset_low": "Low",
        "preset_medium": "Medium",
        "preset_default": "High",
        "preset_ultra": "Ultra",
        "bitrate": "{rate} Mbps at 800p · {rate1080} Mbps at 1080p",
        "preset_custom": "Custom",
        "bitrate.custom": "Bitrate",
        "bitrate.custom.note": "{rate} Mbps at every resolution",
        "audio.codec": "Audio Codec",
        "audio.codec.aac": "AAC",
        "audio.codec.opus": "Opus",
        "audio.kbps": "Bitrate",
        "audio.note.aac": "Opens in every player and video editor",
        "audio.note.opus": "Sounds better at the same bitrate, but some video editors can't open it",
        "mic": "Record Microphone",
        "mic.mono": "Record in Mono",
        "mic.mono.note": "Combines the microphone channels into one, heard equally on both sides",
        "mic.separate": "Save as Separate Track",
        "mic.note.mix": "Mixed into the game audio as one track",
        "mic.note.separate": "Saved as a second audio track",
        "active": "{width}x{height} · {rate} Mbps",
        "height": "Max Height",
        "height.none": "No Limit",
        "menu.default": "{label}\u00a0(Default)",
        "menu.default.recommended": "{label}\u00a0(Default,\u00a0Recommended)",
        "height.pixels": "{height} pixels",
        "height.note": "Width is set automatically to preserve the screen's aspect ratio. The video is never larger than the screen",
        "fps": "Frame Rate",
        "fps.note": "30 FPS lowers the load while recording. The bitrate stays the same",
        "hdr.games": "HDR Games",
        "hdr.games.sdr": "Convert to SDR",
        "hdr.games.hdr": "Record in HDR",
        "hdr.games.sdr.note": "Colors look right on screens and in apps without HDR too",
        "hdr.games.hdr.note": "As bright and vivid as the game on an HDR screen. Saved in HEVC. Colors may look pale in apps without HDR support",
        "hdr.peak": "HDR Peak Brightness",
        "hdr.peak.hdr.note": "Set it to the game's own HDR peak brightness. It is written in the file, for TVs and players to adjust their brightness to",
        "hdr.note": "For HDR games recorded with KMS. Set it to the game's own HDR peak brightness. Anything brighter than white is eased off instead of clipped",
        "hdr.white": "Keep HDR Highlights",
        "hdr.white.203.note": "Most scenes record about as bright as the game shows them (paper white 203)",
        "hdr.white.300.note": "Everything records a little darker, and bright parts like sunlight and reflections lose less detail (paper white 300)",
        "free": "{gb} GB free",
        "last": "Last Recording",
        "folder": "Save Folder",
        "folder.default": "Use Default Folder",
        "folder.unmounted": "Not mounted",
        "folder.fat32": "FAT32: a recording that reaches 4 GB ends there and is saved on the internal drive",
        "recordings": "Recordings",
        "recordings.all": "{count} saved · {size} {unit}",
        "recordings.none": "No recordings",
        "recordings.empty": "No recordings in the save folder yet",
        "recovering": "Recovering…",
        "recovering.waiting": "Waiting to recover",
        "recovering.failed": "Could not recover",
        "recovering.delete.title": "Delete this recording?",
        "recovering.delete.body": "It could not be recovered. What was recorded is deleted.",
        "player.play": "Play/Pause",
        "player.seek": "Seek 5s",
        "player.step": "Previous/Next",
        "player.back": "Back",
        "viewer.play": "Play",
        "viewer.pause": "Pause",
        "viewer.previous": "Previous",
        "viewer.next": "Next",
        "viewer.close": "Close",
        "player.fullscreen": "Full Screen",
        "player.error": "Could not play this recording",
        "player.skipped": "Skipped a damaged part of this recording",
        "delete": "Delete",
        "delete.title": "Delete this recording?",
        "delete.body": "{name} will be deleted from the device. This cannot be undone.",
        "delete.many.title": "Delete {count} recordings?",
        "delete.many.body": "They will be deleted from the device. This cannot be undone.",
        "copy": "Copy",
        "move": "Move",
        "select": "Select",
        "select.count": "{count} selected",
        "select.all": "Select All",
        "select.none": "Deselect All",
        "page.prev": "Previous Page",
        "page.next": "Next Page",
        "page.count": "{page} / {pages}",
        "play": "Play",
        "options": "Options",
        "watch_hdr": "Watch in HDR",
        "watch_hdr.failed": "Could not play this recording in HDR",
        "ok": "OK",
        "drive.title": "Choose a Drive",
        "drive.internal": "Internal Drive",
        "drive.sd": "microSD Card",
        "drive.usb": "USB Drive",
        "drive.none": "No microSD card or USB drive is connected",
        "drive.unmounted": "Not mounted · {fstype}",
        "drive.mounting": "Mounting…",
        "drive.mount_failed": "Could not mount this drive",
        "remove": "Safely Remove Drive",
        "remove.body": "Choose the drive to remove",
        "remove.removing": "Removing…",
        "remove.wait": "Do not pull it out yet. What is left is being written",
        "remove.games": "Steam games are on {name}. They cannot run until it is connected again",
        "remove.done": "You can pull out {name} now",
        "remove.failed": "Could not remove {name}",
        "remove.err.busy": "{name} is in use by another program. Close it and try again",
        "remove.err.recording": "A drive cannot be removed while recording or saving",
        "remove.err.transfer": "A drive cannot be removed while recordings are copied, moved or trimmed",
        "remove.err.gone": "{name} is no longer mounted",
        "remove.err.failed": "Could not remove {name}. Turn the Deck off before pulling it out",
        "transfer.copy.title": "Copying",
        "transfer.move.title": "Moving",
        "transfer.copy.done": "Copy Complete",
        "transfer.move.done": "Move Complete",
        "transfer.copy.cancelled": "Copy Cancelled",
        "transfer.move.cancelled": "Move Cancelled",
        "transfer.failed": "Copy or Move Problem",
        "transfer.count": "{done} of {total} done",
        "transfer.failed.count": "{failed} of {total} could not be copied or moved",
        "transfer.folder": "To {folder}",
        "transfer.hide": "Close",
        "transfer.copy.running": "Copying {index}/{total} · {percent}%",
        "transfer.move.running": "Moving {index}/{total} · {percent}%",
        "transfer.cancel": "Cancel",
        "transfer.busy": "Another job is still running",
        "transfer.trim.running": "Trimming · {percent}%",
        "trim": "Trim",
        "trim.made": "Trimmed",
        "trim.length": "{length} · about {size} {unit}",
        "trim.move.start": "Move Start",
        "trim.move.end": "Move End",
        "trim.side": "Start/End",
        "trim.seek": "Seek 2s",
        "trim.adjust": "Adjust",
        "trim.done": "Done",
        "trim.revert": "Undo",
        "trim.preview": "Preview",
        "trim.stop": "Stop",
        "trim.save": "Save",
        "trim.save.title": "Save this part?",
        "trim.save.body": "It is saved as a new file. The original recording stays as it is.",
        "trim.saving": "Saving…",
        "trim.cannot": "This recording cannot be trimmed",
        "trim.failed": "Could not save the trimmed part",
        "trim.no_space": "Not enough free space to save it",
        "err.transfer_invalid": "Those recordings are no longer there",
        "err.transfer_busy": "Another copy, move or trim is still running",
        "err.transfer_same_folder": "Choose a folder other than the save folder",
        "err.transfer_not_writable": "Can't write to that folder",
        "err.transfer_no_space": "Not enough free space in that folder",
        "err.transfer_too_large": "Recordings over 4 GB cannot be copied or moved to a FAT32 drive",
        "err.output_invalid": "Can't save to that folder",
        "pattern": "Show Color Test Pattern",
        "pattern.note": "Full screen over the Steam UI. Tap the screen or wait 60 seconds to close it. Not visible while a game is running",
        "shots": "Screenshots",
        "shots.note": "Copies · Folder · HDR",
        "shots.copies": "Save External Copies",
        "shots.copies.note": "Steam setting · Also saves a PNG in the folder",
        "shots.folder": "Screenshot Folder",
        "shots.folder.missing": "This folder is missing, so no files are saved",
        "shots.folder.unwritable": "Files can't be saved in this folder",
        "shots.hdr.gamescope": "Steam Only",
        "shots.hdr.plugin": "By Plugin",
        "shots.hdr.avif": "Save as AVIF",
        "shots.hdr.gamescope.note": "Saved only in Steam's library, not in the folder",
        "shots.hdr.gamescope.note.copies": "Saves Steam's PNG, converted to SDR, in the folder",
        "shots.hdr.plugin.note": "Saves a PNG in the folder, converted as recordings are",
        "shots.hdr.plugin.note.copies": "Saves Steam's PNG and one converted as recordings are in the folder",
        "shots.keep.off.note": "Most scenes are saved about as bright as the game shows them",
        "shots.keep.on.note": "Everything is a little darker, and bright parts like sunlight and reflections lose less detail",
        "shots.hdr.avif.note": "Saves a file in the folder, in HDR instead of SDR. Some apps can't open it",
        "shots.hdr.avif.note.copies": "Saves Steam's PNG and a file in HDR in the folder. Some apps can't open the HDR one",
        "tools": "Tools",
        "tools.note": "Log · Test pattern",
        "length.s": "{s} sec",
        "length.m": "{m} min",
        "length.ms": "{m} min {s} sec",
        "replay": "Instant Replay",
        "replay.off": "Keeps recording while you play, holding only the latest moments, to save when you want",
        "replay.waiting": "Recording starts when you run a game",
        "replay.behind": "Recording starts when you go back to the game",
        "replay.starting": "Starting…",
        "replay.on": "Recording · Saves up to {length}",
        "replay.paused": "Starts again when the recording ends",
        "replay.length": "Replay Length",
        "replay.game": "Game Only",
        "replay.game.note": "Leaves out the performance overlay, Steam menus and notifications. Holds the whole screen while a mouse cursor shows or a recording is made",
        "replay.game.note.pw": "Leaves out the performance overlay, Steam menus and notifications. Holds the whole screen while a recording is made",
        "replay.shortcut": "Save Shortcut",
        "replay.shortcut.note": "Saves a replay with two buttons. Hold {steam} or {qam} first to keep the game from getting them",
        "replay.shortcut.title": "Replay Save Shortcut",
        "replay.achievements": "Save Achievements",
        "replay.achievements.note": "Saves 25 sec before and 5 sec after",
        "replay.store": "Temporary Storage",
        "replay.store.memory": "Memory",
        "replay.store.auto": "Auto",
        "replay.store.ssd": "SSD",
        "replay.size": "About {size} {unit} · {width}×{height}, {length}",
        "replay.good": "Recommended",
        "replay.possible": "Possible",
        "replay.caution": "Caution",
        "replay.bad": "Not suitable",
        "replay.auto": "{word}: using {store} now",
        "replay.auto.bad": "The length is cut short: using memory now",
        "replay.auto.memory": "memory",
        "replay.auto.ssd": "the SSD",
        "replay.memory.good": "Nothing is written to the disk",
        "replay.memory.caution": "Heavy games may run short of memory",
        "replay.memory.bad": "Memory holds only about the last {length}",
        "replay.ssd.good": "Writes about {size} {unit} an hour to the SSD while recording",
        "replay.ssd.possible": "Memory is enough. The SSD would be written to at about {size} {unit} an hour",
        "replay.ssd.bad": "Needs at least {size} {unit} free on the internal drive",
        "replay.room": "Saving a replay needs at least {size} {unit} free on the internal drive",
        "locked.recording": "Cannot be changed while recording",
        "locked.recording.mic": "Only the mic can change while recording",
        "locked.replay": "Cannot be changed during a replay",
        "locked.replay.mic": "Only the mic can change during a replay",
        "replay.fat32": "The save folder's drive is FAT32: replays over 4\u00a0GB are saved on the internal drive",
        "replay.anew": "Changing the length or the storage clears what is held and starts recording anew",
        "replay.anew.later": "Changing the length or the storage clears what is held and starts anew once the recording ends",
        "replay.save": "Save",
        "replay.saving": "Saving",
        "replay.save.clip": "Save Replay",
        "replay.clip": "Replay",
        "replay.clip.recovered": "Recovered Replay",
        "log": "View Log",
        "log.note": "Recent recordings, how they were captured, and any problems",
        "log.empty": "Nothing has been recorded yet",
        "log.empty.problems": "No problems",
        "log.problems": "Problems Only",
        "log.all": "Show All",
        "log.kept": "Only recent records are kept",
        "log.now.usual": "The last recording used the standard method",
        "log.now.fallback": "The last recording used a fallback method",
        "log.today": "Today",
        "log.yesterday": "Yesterday",
        "log.saved": "Saved",
        "log.fallback": "Fallback method",
        "log.switched": "Switched while recording",
        "log.partly": "Saved with a problem",
        "log.failed": "Not saved",
        "log.start": "Did not start",
        "log.recording": "Recording now",
        "log.open": "End not recorded",
        "log.recovered": "Recovered",
        "log.recover_failed": "Not recovered",
        "log.problem": "Problem",
        "log.reason": "Reason: {reason}",
        "log.detail": "Details: {detail}",
        "log.way.pipewire": "Recorded with PipeWire instead of KMS. Games may slow down slightly more",
        "log.way.kms": "Recorded with KMS instead of PipeWire",
        "log.way.gst": "Uses more CPU than usual",
        "log.way.ffmpeg": "Games may slow down more than usual",
        "log.way.composited": "Games may slow down more than usual",
        "log.way.ffmpeg_hdr": "Games may slow down more than usual, and it uses more CPU",
        "log.way.switched": "Games may have slowed down more than usual from then on",
        "log.reason.off": "The fallback method was chosen with the zerocopy-off file",
        "log.reason.ffmpeg": "This system's FFmpeg version is not supported. Check for a plugin update",
        "log.reason.encoder": "This system's FFmpeg has no hardware encoder (h264_vaapi)",
        "log.reason.no_screen": "There was no picture from the screen. It may have been off, or not in game mode",
        "log.reason.driver": "This device's graphics driver does not give the information needed",
        "log.reason.gstreamer": "This system has no GStreamer for Python",
        "log.reason.libpipewire": "This system has no libpipewire",
        "log.reason.buffers": "The screen could not be read directly on the GPU",
        "log.reason.format": "The screen showed a format that cannot be read directly",
        "log.reason.screen": "The screen's format or size changed",
        "log.reason.space": "There was no free space left",
        "log.reason.display": "The screen settings from the last recording could not be put back yet",
        "log.reason.taken": "Another recording, such as Steam's, was already using PipeWire",
        "log.reason.unknown": "Not in the log",
        "log.recovered.note": "An interrupted recording was recovered",
        "log.recover_failed.note": "An interrupted recording could not be recovered. It can be deleted in the recordings list",
        "log.transfer_failed": "Could not be copied, moved or trimmed",
        "log.unknown": "An unexpected error occurred",
        "err.start_failed": "Could not start recording",
        "err.capture_stopped": "Recording stopped unexpectedly. The part captured so far was saved.",
        "err.file_limit": "Ended at 4 GB, saved on the internal drive",
        "err.saved_elsewhere": "Over 4 GB, so it was saved on the internal drive",
        "err.slept": "Sleep ended the recording. The part before it was saved.",
        "err.save_failed": "Could not save the recording",
        "err.output_missing": "The save folder's drive was not found. Check that it is connected",
        "err.drive_removed": "The save folder's drive was disconnected, so recording stopped. Connect it again to save what was recorded",
        "err.remount_failed": "The save folder's drive was not found. Connect it and try again",
        "err.audio_stopped": "Game audio recording stopped. The video continues without it.",
        "err.mic_stopped": "Microphone recording stopped. The video continues without it.",
        "err.mic_missing": "No microphone was found. Recording without it.",
        "err.replay_stopped": "Instant replay was turned off because of a problem. Try turning it on again",
        "err.replay_waits": "The save folder's drive was not found. Connect it again to save the replay",
        "err.replay_not_saved": "Could not save the replay",
        "err.replay_elsewhere": "Over 4 GB, so it was saved on the internal drive",
        "update": "Update",
        "update.new": "New Version {version}",
        "update.current": "Current: {version}",
        "update.failed": "Couldn't update",
        "update.check": "Check for Updates",
        "update.latest": "Up to date",
        "update.unchecked": "Not checked yet",
        "update.checking": "Checking…",
        "update.check.unreachable": "Couldn't connect to GitHub",
        "update.check.limited": "GitHub is busy. Try again later",
        "update.check.invalid": "Couldn't read the release",
        "update.auto": "Automatic Update Check",
        "update.auto.note": "Checks GitHub once a day",
        "update.pre": "Include Pre-releases",
        "update.pre.note": "Also looks for test versions before their release",
        "update.later": "Later",
        "update.again": "Try Again",
        "update.page": "View on GitHub",
        "update.getting": "Getting…",
        "update.locked": "You can update after the recording ends",
        "update.locked.transfer": "You can update after the copy, move or trim ends",
        "update.replay": "Updating clears the replay being recorded",
        "update.err.unreachable": "Couldn't connect to GitHub. Check the internet connection",
        "update.err.limited": "GitHub is limiting requests. Try again later",
        "update.err.invalid": "The download did not pass the check, so nothing was updated",
        "update.err.space": "There is not enough free space on the internal drive",
        "update.err.changed": "A newer version is out. Its release notes are shown now",
        "update.err.withdrawn": "This version is no longer available",
        "update.err.unknown": "Couldn't update",
        "update.err.decky": "Couldn't update. Install the ZIP in your Downloads folder from Developer in Decky's settings",
        "update.err.nowhere": "Couldn't update. Download the ZIP from GitHub and install it from Developer in Decky's settings",
        "dismiss": "Dismiss",
        "remount": "Mount Again",
        "toast.saved": "Recording saved",
        "toast.failed": "Recording problem",
        "toast.replay": "Replay saved",
        "toast.replay.failed": "Replay problem",
        "toast.shot.late": "Steam missed a screenshot",
        "toast.shot.late.note": "Saved a slightly later scene instead",
        "toast.shot.failed": "Screenshot problem",
        "toast.shot.failed.note": "The HDR screenshot was not saved",
    },
    ko: {
        "status.loading": "불러오는 중…",
        "status.idle": "대기 중",
        "status.starting": "시작하는 중…",
        "status.saving": "저장하는 중…",
        "action.start": "녹화 시작",
        "close_on_start": "녹화 시작 시 메뉴 닫기",
        "sounds": "녹화 효과음",
        "sounds.note": "시작 소리는 영상에 담길 수 있습니다",
        "sounds.start": "시작",
        "sounds.stop": "종료",
        "sounds.replay": "리플레이",
        "saved_toast": "저장 완료 알림",
        "saved_toast.note": "녹화가 저장되면 알림을 띄웁니다. 오류 알림은 항상 표시됩니다",
        "shortcut": "녹화 단축키",
        "shortcut.note": "버튼 두 개로 녹화를 시작하고 중지합니다. {steam}이나 {qam}를 먼저 누르면 게임에 전달되지 않습니다",
        "shortcut.title": "녹화 단축키",
        "shortcut.first": "버튼 1",
        "shortcut.second": "버튼 2",
        "shortcut.press": "눌러서 지정",
        "shortcut.waiting": "입력 대기 중…",
        "shortcut.reset": "초기화",
        "shortcut.two": "버튼 두 개를 함께 눌렀다 떼세요",
        "shortcut.game": "{steam}이나 {qam} 없이 고른 조합은 게임에도 눌리니, 게임에서 쓰지 않는 버튼을 고르세요",
        "shortcut.other.steam": "Xbox·PS·홈 버튼은 {steam}으로 인식합니다",
        "shortcut.other.missing": "{buttons}가 없는 컨트롤러에서는 쓸 수 없습니다",
        "shortcut.same": "녹화 단축키와 같은 조합입니다",
        "shortcut.same.replay": "리플레이 저장 단축키와 같은 조합입니다",
        "shortcut.save": "저장",
        "shortcut.cancel": "취소",
        "shortcut.steam": "Steam 단축키와 중복됩니다: {use}",
        "shortcut.steam.quit": "길게 누르면 게임 강제 종료",
        "shortcut.steam.keyboard": "키보드 열기",
        "shortcut.steam.record": "Steam 녹화 시작/중지",
        "shortcut.steam.marker": "Steam 녹화에 마커 추가",
        "shortcut.steam.clip": "Steam 녹화 클립 저장",
        "shortcut.steam.screenshot": "스크린샷",
        "shortcut.steam.magnifier": "돋보기",
        "shortcut.steam.reader": "화면 낭독기 켜기/끄기",
        "shortcut.steam.click": "마우스 클릭",
        "shortcut.steam.key": "키보드 키 입력",
        "shortcut.warn.title": "Steam 녹화와 겹치는 단축키",
        "shortcut.warn": "{buttons} 조합은 Steam 게임 녹화의 단축키이기도 해서 두 녹화가 함께 시작될 수 있습니다. 여기서 쓰려면 Steam 설정에서 게임 녹화를 꺼 주세요",
        "shortcut.warn.open": "게임 녹화 설정 열기",
        "shortcut.warn.ignore": "무시",
        "button.up": "방향 ↑",
        "button.down": "방향 ↓",
        "button.left": "방향 ←",
        "button.right": "방향 →",
        "button.menu": "메뉴 (☰)",
        "button.view": "보기 (⧉)",
        "button.qam": "빠른 액세스 (⋯)",
        "action.stop": "중지하고 저장",
        "tab.display": "화면",
        "tab.audio": "오디오",
        "tab.options": "설정",
        "tab.replay": "리플레이",
        "tab.saved": "저장",
        "method": "캡처 방식",
        "method.kms": "KMS",
        "method.pw": "PipeWire",
        "method.kms.note": "마우스 커서와 오버레이 포함 화면 전체 녹화",
        "method.pw.note": "게임, Steam UI, 빠른 메뉴, 알림 녹화",
        "original.label": "원본 색 유지",
        "original.auto": "자동",
        "original.always": "항상",
        "original.off": "끔",
        "original.note.auto": "게임을 원본 색으로 녹화합니다. 화면 효과나 크기 조절 때문에 필요할 때만 화면 색이 바뀌며, 그 순간 녹화 색이 잠깐 다를 수 있습니다",
        "original.note.always": "게임을 항상 원본 색으로 녹화합니다",
        "original.note.off": "녹화 중에도 화면 색을 바꾸지 않습니다. 게임은 원본 색으로 녹화되지만, 일부 화면 효과나 크기 조절을 쓰는 동안에는 채도나 야간 모드 같은 화면 설정이 녹화에 담깁니다",
        "original.screen.oled": "대신 녹화하는 동안 화면 색이 진해지고 패널 얼룩이 보일 수 있습니다",
        "original.screen.oled.plain": "대신 녹화하는 동안 패널 얼룩이 보일 수 있습니다",
        "original.screen.vivid": "대신 녹화하는 동안 화면 색이 진해 보일 수 있습니다",
        "original.screen.pale": "대신 녹화하는 동안 화면 색이 흐려 보일 수 있습니다",
        "original.replay": "리플레이만 녹화할 때는 '자동'과 같습니다",
        "hdr.external": "HDR10 화면",
        "hdr.external_sdr": "HDR10 화면",
        "video.codec": "영상 코덱",
        "video.codec.h264": "H.264",
        "video.codec.hevc": "HEVC",
        "video.note.hevc": "같은 화질에서 용량이 더 작습니다. 오래된 기기나 일부 편집 프로그램에서는 열리지 않을 수 있습니다",
        "quality": "녹화 품질",
        "preset_low": "낮음",
        "preset_medium": "중간",
        "preset_default": "높음",
        "preset_ultra": "가장 높음",
        "bitrate": "800p {rate} Mbps · 1080p {rate1080} Mbps",
        "preset_custom": "직접 설정",
        "bitrate.custom": "비트레이트",
        "bitrate.custom.note": "모든 해상도에서 {rate} Mbps",
        "audio.codec": "오디오 코덱",
        "audio.codec.aac": "AAC",
        "audio.codec.opus": "Opus",
        "audio.kbps": "비트레이트",
        "audio.note.aac": "모든 플레이어와 영상 편집 프로그램에서 열립니다",
        "audio.note.opus": "같은 비트레이트에서 음질이 더 좋지만, 일부 영상 편집 프로그램에서 열리지 않을 수 있습니다",
        "mic": "마이크 녹음",
        "mic.mono": "모노로 녹음",
        "mic.mono.note": "마이크 채널을 하나로 합쳐 양쪽에서 똑같이 들리게 합니다",
        "mic.separate": "별도 트랙으로 저장",
        "mic.note.mix": "게임 소리와 섞어 한 트랙으로 저장합니다",
        "mic.note.separate": "두 번째 오디오 트랙으로 저장합니다",
        "active": "{width}x{height} · {rate} Mbps",
        "height": "최대 세로 길이",
        "height.none": "제한 없음",
        "menu.default": "{label}\u00a0(기본값)",
        "menu.default.recommended": "{label}\u00a0(기본값,\u00a0추천)",
        "height.pixels": "{height}픽셀",
        "height.note": "가로 길이는 화면 비율에 맞게 자동으로 정해집니다. 화면보다 크게 녹화하지 않습니다",
        "fps": "프레임 레이트",
        "fps.note": "30 FPS는 녹화 부담이 줄어듭니다. 비트레이트는 같습니다",
        "hdr.games": "HDR 게임",
        "hdr.games.sdr": "SDR로 변환",
        "hdr.games.hdr": "HDR로 녹화",
        "hdr.games.sdr.note": "HDR을 지원하지 않는 화면과 앱에서도 색이 제대로 보입니다",
        "hdr.games.hdr.note": "HDR 화면에서 게임처럼 밝고 선명합니다. HEVC로 저장되며, HDR을 지원하지 않는 앱에서는 색이 옅게 보일 수 있습니다",
        "hdr.peak": "HDR 최대 밝기",
        "hdr.peak.hdr.note": "게임의 HDR 최대 밝기 설정과 같게 맞추세요. TV와 플레이어가 밝기를 맞출 때 참고하도록 파일에 적힙니다",
        "hdr.note": "KMS로 HDR 게임을 녹화할 때 쓰입니다. 게임의 HDR 최대 밝기 설정과 같게 맞추세요. 흰색보다 밝은 부분은 잘리지 않고 부드럽게 줄어듭니다",
        "hdr.white": "HDR 하이라이트 보존",
        "hdr.white.203.note": "대부분의 장면이 게임 화면과 비슷한 밝기로 녹화됩니다 (페이퍼화이트 203)",
        "hdr.white.300.note": "전체가 조금 어두워지는 대신 햇빛이나 반사광 같은 밝은 부분이 덜 뭉개집니다 (페이퍼화이트 300)",
        "free": "남은 공간 {gb}GB",
        "last": "최근 녹화",
        "folder": "저장 위치",
        "folder.default": "기본 위치로 되돌리기",
        "folder.unmounted": "마운트 안 됨",
        "folder.fat32": "FAT32: 4GB에 닿으면 녹화가 끝나고 내장 저장소에 저장됩니다",
        "recordings": "녹화 목록",
        "recordings.all": "{count}개 · 총 {size}{unit}",
        "recordings.none": "녹화 없음",
        "recordings.empty": "저장 위치에 녹화가 아직 없습니다",
        "recovering": "복구 중…",
        "recovering.waiting": "복구 대기",
        "recovering.failed": "복구 실패",
        "recovering.delete.title": "이 녹화를 삭제할까요?",
        "recovering.delete.body": "복구하지 못한 녹화입니다. 녹화된 내용이 삭제됩니다.",
        "player.play": "재생/일시정지",
        "player.seek": "5초 이동",
        "player.step": "이전/다음",
        "player.back": "뒤로",
        "viewer.play": "재생",
        "viewer.pause": "일시정지",
        "viewer.previous": "이전",
        "viewer.next": "다음",
        "viewer.close": "닫기",
        "player.fullscreen": "전체 화면",
        "player.error": "이 녹화를 재생하지 못했습니다",
        "player.skipped": "이 녹화의 손상된 부분을 건너뛰었습니다",
        "delete": "삭제",
        "delete.title": "이 녹화를 삭제할까요?",
        "delete.body": "{name}을(를) 기기에서 삭제합니다. 되돌릴 수 없습니다.",
        "delete.many.title": "녹화 {count}개를 삭제할까요?",
        "delete.many.body": "기기에서 삭제합니다. 되돌릴 수 없습니다.",
        "copy": "복사",
        "move": "이동",
        "select": "선택",
        "select.count": "{count}개 선택",
        "select.all": "모두 선택",
        "select.none": "선택 해제",
        "page.prev": "이전 페이지",
        "page.next": "다음 페이지",
        "page.count": "{page} / {pages}",
        "play": "재생",
        "options": "옵션",
        "watch_hdr": "HDR로 보기",
        "watch_hdr.failed": "이 녹화를 HDR로 재생하지 못했습니다",
        "ok": "확인",
        "drive.title": "드라이브 선택",
        "drive.internal": "내장 드라이브",
        "drive.sd": "microSD 카드",
        "drive.usb": "USB 드라이브",
        "drive.none": "연결된 microSD 카드나 USB 드라이브가 없습니다",
        "drive.unmounted": "마운트 안 됨 · {fstype}",
        "drive.mounting": "마운트하는 중…",
        "drive.mount_failed": "이 드라이브를 마운트하지 못했습니다",
        "remove": "드라이브 안전하게 제거",
        "remove.body": "제거할 드라이브를 선택하세요",
        "remove.removing": "제거하는 중…",
        "remove.wait": "아직 뽑지 마세요. 남은 데이터를 쓰는 중입니다",
        "remove.games": "{name}에 Steam 게임이 있습니다. 제거하면 다시 연결할 때까지 실행할 수 없습니다",
        "remove.done": "이제 {name} 드라이브를 뽑아도 됩니다",
        "remove.failed": "{name} 드라이브를 제거하지 못했습니다",
        "remove.err.busy": "다른 프로그램이 {name} 드라이브를 쓰고 있습니다. 그 프로그램을 닫은 뒤 다시 시도하세요",
        "remove.err.recording": "녹화하거나 저장하는 동안에는 드라이브를 제거할 수 없습니다",
        "remove.err.transfer": "녹화를 복사, 이동하거나 자르는 동안에는 드라이브를 제거할 수 없습니다",
        "remove.err.gone": "{name} 드라이브는 이미 마운트가 해제되었습니다",
        "remove.err.failed": "{name} 드라이브를 제거하지 못했습니다. 뽑기 전에 Deck의 전원을 끄세요",
        "transfer.copy.title": "복사 중",
        "transfer.move.title": "이동 중",
        "transfer.copy.done": "복사 완료",
        "transfer.move.done": "이동 완료",
        "transfer.copy.cancelled": "복사 취소됨",
        "transfer.move.cancelled": "이동 취소됨",
        "transfer.failed": "복사·이동 문제 발생",
        "transfer.count": "{total}개 중 {done}개 완료",
        "transfer.failed.count": "{total}개 중 {failed}개를 복사하거나 이동하지 못했습니다",
        "transfer.folder": "대상: {folder}",
        "transfer.hide": "닫기",
        "transfer.copy.running": "복사 중 {index}/{total} · {percent}%",
        "transfer.move.running": "이동 중 {index}/{total} · {percent}%",
        "transfer.cancel": "취소",
        "transfer.busy": "다른 작업이 진행 중입니다",
        "transfer.trim.running": "자르는 중 · {percent}%",
        "trim": "구간 자르기",
        "trim.made": "자름",
        "trim.length": "{length} · 약 {size} {unit}",
        "trim.move.start": "시작 위치 이동",
        "trim.move.end": "끝 위치 이동",
        "trim.side": "시작/끝 선택",
        "trim.seek": "2초 이동",
        "trim.adjust": "위치 조절",
        "trim.done": "완료",
        "trim.revert": "되돌리기",
        "trim.preview": "구간 재생",
        "trim.stop": "멈춤",
        "trim.save": "저장",
        "trim.save.title": "이 구간을 저장할까요?",
        "trim.save.body": "새 파일로 저장합니다. 원본 녹화는 그대로 남습니다.",
        "trim.saving": "저장하는 중…",
        "trim.cannot": "이 녹화는 자를 수 없습니다",
        "trim.failed": "자른 부분을 저장하지 못했습니다",
        "trim.no_space": "저장할 공간이 부족합니다",
        "err.transfer_invalid": "그 녹화가 더 이상 없습니다",
        "err.transfer_busy": "다른 복사, 이동이나 자르기가 아직 진행 중입니다",
        "err.transfer_same_folder": "저장 위치가 아닌 다른 폴더를 고르세요",
        "err.transfer_not_writable": "그 폴더에는 쓸 수 없습니다",
        "err.transfer_no_space": "그 폴더에 남은 공간이 부족합니다",
        "err.transfer_too_large": "FAT32 드라이브에는 4GB가 넘는 녹화를 복사하거나 이동할 수 없습니다",
        "err.output_invalid": "그 폴더에는 저장할 수 없습니다",
        "pattern": "색상 테스트 패턴 표시",
        "pattern.note": "Steam 화면 위에 전체 화면으로 표시합니다. 화면을 탭하거나 60초가 지나면 닫힙니다. 게임 실행 중에는 보이지 않습니다",
        "shots": "스크린샷",
        "shots.note": "외부 복사본 · 폴더 · HDR",
        "shots.copies": "외부 복사본 저장",
        "shots.copies.note": "Steam 설정 · 폴더에 PNG로도 저장",
        "shots.folder": "스크린샷 폴더",
        "shots.folder.missing": "폴더가 없어 파일이 저장되지 않습니다",
        "shots.folder.unwritable": "이 폴더에는 파일을 저장할 수 없습니다",
        "shots.hdr.gamescope": "Steam 그대로",
        "shots.hdr.plugin": "플러그인이 변환",
        "shots.hdr.avif": "AVIF로 저장",
        "shots.hdr.gamescope.note": "Steam 라이브러리에만 저장하고, 폴더에는 저장하지 않습니다",
        "shots.hdr.gamescope.note.copies": "Steam이 SDR로 변환한 PNG를 폴더에 저장합니다",
        "shots.hdr.plugin.note": "녹화와 같은 방식으로 변환한 PNG를 폴더에 저장합니다",
        "shots.hdr.plugin.note.copies": "Steam의 PNG와, 녹화와 같은 방식으로 변환한 PNG를 폴더에 저장합니다",
        "shots.keep.off.note": "대부분의 장면이 게임 화면과 비슷한 밝기로 저장됩니다",
        "shots.keep.on.note": "전체가 조금 어두워지는 대신 햇빛이나 반사광 같은 밝은 부분이 덜 뭉개집니다",
        "shots.hdr.avif.note": "SDR로 변환하지 않은 HDR 파일을 폴더에 저장합니다. 일부 앱에서는 열리지 않을 수 있습니다",
        "shots.hdr.avif.note.copies": "Steam의 PNG와 HDR 파일을 폴더에 저장합니다. HDR 파일은 일부 앱에서 열리지 않을 수 있습니다",
        "tools": "도구",
        "tools.note": "로그 · 테스트 패턴",
        "length.s": "{s}초",
        "length.m": "{m}분",
        "length.ms": "{m}분 {s}초",
        "replay": "인스턴트 리플레이",
        "replay.off": "게임 중에 계속 녹화하면서 최근 장면만 남겨 두고, 원할 때 저장합니다",
        "replay.waiting": "게임을 실행하면 녹화를 시작합니다",
        "replay.behind": "게임으로 돌아가면 녹화를 시작합니다",
        "replay.starting": "시작하는 중…",
        "replay.on": "녹화 중 · 최대 {length}까지 저장",
        "replay.paused": "일반 녹화가 끝나면 다시 시작합니다",
        "replay.length": "리플레이 길이",
        "replay.game": "게임 화면만 녹화",
        "replay.game.note": "성능 오버레이, Steam 메뉴, 알림을 빼고 담습니다. 마우스 커서가 보이거나 일반 녹화를 하는 동안에는 화면 전체를 담습니다",
        "replay.game.note.pw": "성능 오버레이, Steam 메뉴, 알림을 빼고 담습니다. 일반 녹화를 하는 동안에는 화면 전체를 담습니다",
        "replay.shortcut": "저장 단축키",
        "replay.shortcut.note": "버튼 두 개로 리플레이를 저장합니다. {steam}이나 {qam}를 먼저 누르면 게임에 전달되지 않습니다",
        "replay.shortcut.title": "리플레이 저장 단축키",
        "replay.achievements": "도전 과제 자동 저장",
        "replay.achievements.note": "달성 25초 전부터 5초 뒤까지 저장합니다",
        "replay.store": "임시 저장 위치",
        "replay.store.memory": "메모리",
        "replay.store.auto": "자동",
        "replay.store.ssd": "SSD",
        "replay.size": "예상 약 {size}{unit} · {width}×{height}, {length}",
        "replay.good": "추천",
        "replay.possible": "가능",
        "replay.caution": "주의",
        "replay.bad": "맞지 않음",
        "replay.auto": "{word}: 지금은 {store} 사용합니다",
        "replay.auto.bad": "길이가 줄어듭니다: 지금은 메모리를 사용합니다",
        "replay.auto.memory": "메모리를",
        "replay.auto.ssd": "SSD를",
        "replay.memory.good": "디스크에 쓰지 않습니다",
        "replay.memory.caution": "무거운 게임에서는 메모리가 모자랄 수 있습니다",
        "replay.memory.bad": "메모리에는 최근 약 {length}만 담깁니다",
        "replay.ssd.good": "녹화하는 동안 SSD에 한 시간에 약 {size}{unit}를 씁니다",
        "replay.ssd.possible": "메모리로 충분합니다. SSD에 두면 한 시간에 약 {size}{unit}를 씁니다",
        "replay.ssd.bad": "내장 저장소에 빈 공간이 {size}{unit} 이상 필요합니다",
        "replay.room": "리플레이를 저장하려면 내장 저장소에 빈 공간이 {size}{unit} 이상 필요합니다",
        "locked.recording": "녹화 중에는 바꿀 수 없습니다",
        "locked.recording.mic": "녹화 중에는 마이크만 바꿀 수 있습니다",
        "locked.replay": "리플레이 녹화 중에는 바꿀 수 없습니다",
        "locked.replay.mic": "리플레이 녹화 중에는 마이크만 바꿀 수 있습니다",
        "replay.fat32": "저장 위치가 FAT32라 4GB가 넘으면 내장 저장소에 저장합니다",
        "replay.anew": "길이나 위치를 바꾸면 임시 저장된 장면을 지우고 새로 녹화합니다",
        "replay.anew.later": "길이나 위치를 바꾸면 녹화가 끝난 뒤 장면을 지우고 새로 녹화합니다",
        "replay.save": "저장",
        "replay.saving": "저장 중",
        "replay.save.clip": "리플레이 저장",
        "replay.clip": "리플레이",
        "replay.clip.recovered": "복구된 리플레이",
        "log": "로그 보기",
        "log.note": "최근 녹화의 방식과 결과, 문제를 확인합니다",
        "log.empty": "아직 녹화 기록이 없습니다",
        "log.empty.problems": "문제가 없습니다",
        "log.problems": "문제만 보기",
        "log.all": "모두 보기",
        "log.kept": "최근 기록만 보관됩니다",
        "log.now.usual": "마지막 녹화는 기본 방식으로 녹화되었습니다",
        "log.now.fallback": "마지막 녹화는 예비 방식으로 녹화되었습니다",
        "log.today": "오늘",
        "log.yesterday": "어제",
        "log.saved": "저장됨",
        "log.fallback": "예비 방식으로 녹화됨",
        "log.switched": "도중에 예비 방식으로 바뀜",
        "log.partly": "문제가 있었지만 저장됨",
        "log.failed": "저장되지 않음",
        "log.start": "시작 실패",
        "log.recording": "녹화 중",
        "log.open": "종료 기록 없음",
        "log.recovered": "복구됨",
        "log.recover_failed": "복구 실패",
        "log.problem": "문제 발생",
        "log.reason": "이유: {reason}",
        "log.detail": "오류 내용: {detail}",
        "log.way.pipewire": "KMS 대신 PipeWire로 녹화했습니다. 게임 성능이 조금 더 떨어질 수 있습니다",
        "log.way.kms": "PipeWire 대신 KMS로 녹화했습니다",
        "log.way.gst": "CPU를 평소보다 더 많이 사용합니다",
        "log.way.ffmpeg": "게임 성능이 평소보다 더 떨어질 수 있습니다",
        "log.way.composited": "게임 성능이 평소보다 더 떨어질 수 있습니다",
        "log.way.ffmpeg_hdr": "게임 성능이 평소보다 더 떨어질 수 있고, CPU도 더 많이 사용합니다",
        "log.way.switched": "바뀐 뒤로 게임 성능이 평소보다 더 떨어졌을 수 있습니다",
        "log.reason.off": "zerocopy-off 파일로 예비 방식을 선택했습니다",
        "log.reason.ffmpeg": "이 시스템의 FFmpeg 버전을 지원하지 않습니다. 플러그인 업데이트를 확인하세요",
        "log.reason.encoder": "이 시스템의 FFmpeg에 하드웨어 인코더(h264_vaapi)가 없습니다",
        "log.reason.no_screen": "화면을 받지 못했습니다. 화면이 꺼졌거나 게임 모드가 아니었을 수 있습니다",
        "log.reason.driver": "이 기기의 그래픽 드라이버가 필요한 정보를 제공하지 않습니다",
        "log.reason.gstreamer": "이 시스템에 Python용 GStreamer가 없습니다",
        "log.reason.libpipewire": "이 시스템에 libpipewire가 없습니다",
        "log.reason.buffers": "화면을 GPU에서 바로 읽지 못했습니다",
        "log.reason.format": "화면에 바로 읽을 수 없는 형식이 있었습니다",
        "log.reason.screen": "화면의 형식이나 크기가 바뀌었습니다",
        "log.reason.space": "저장 공간이 부족합니다",
        "log.reason.display": "지난 녹화에서 바꾼 화면 설정을 아직 되돌리지 못했습니다",
        "log.reason.taken": "Steam 녹화 등 다른 녹화가 PipeWire를 먼저 쓰고 있었습니다",
        "log.reason.unknown": "로그에 남아 있지 않습니다",
        "log.recovered.note": "중단된 녹화를 복구했습니다",
        "log.recover_failed.note": "중단된 녹화를 복구하지 못했습니다. 녹화 목록에서 삭제할 수 있습니다",
        "log.transfer_failed": "복사하거나 이동하거나 자르지 못했습니다",
        "log.unknown": "예상하지 못한 오류가 발생했습니다",
        "err.start_failed": "녹화를 시작하지 못했습니다",
        "err.capture_stopped": "녹화가 예기치 않게 중단되었습니다. 그때까지 녹화된 부분은 저장했습니다.",
        "err.file_limit": "4GB에 닿아 끝났고, 내장 저장소에 저장했습니다",
        "err.saved_elsewhere": "4GB가 넘어 내장 저장소에 저장했습니다",
        "err.slept": "절전으로 녹화를 마쳤습니다. 절전 전까지 녹화된 부분은 저장했습니다.",
        "err.save_failed": "녹화를 저장하지 못했습니다",
        "err.output_missing": "저장 위치 드라이브를 찾을 수 없습니다. 연결되어 있는지 확인하세요",
        "err.drive_removed": "저장 위치 드라이브 연결이 끊겨 녹화가 중단되었습니다. 다시 연결하면 그때까지 녹화된 부분을 저장합니다",
        "err.remount_failed": "저장 위치 드라이브를 찾지 못했습니다. 드라이브를 연결한 뒤 다시 시도하세요",
        "err.audio_stopped": "게임 소리 녹음이 중단되었습니다. 영상은 계속 녹화합니다.",
        "err.mic_stopped": "마이크 녹음이 중단되었습니다. 영상은 계속 녹화합니다.",
        "err.mic_missing": "마이크를 찾지 못했습니다. 마이크 없이 녹화합니다.",
        "err.replay_stopped": "문제가 생겨 인스턴트 리플레이가 꺼졌습니다. 다시 켜 보세요",
        "err.replay_waits": "저장 위치 드라이브를 찾을 수 없습니다. 다시 연결하면 최근 장면을 저장합니다",
        "err.replay_not_saved": "최근 장면을 저장하지 못했습니다",
        "err.replay_elsewhere": "4GB가 넘어 내장 저장소에 저장했습니다",
        "update": "업데이트",
        "update.new": "새 버전 {version}",
        "update.current": "현재 {version}",
        "update.failed": "업데이트하지 못했습니다",
        "update.check": "업데이트 확인",
        "update.latest": "최신 버전입니다",
        "update.unchecked": "아직 확인하지 않음",
        "update.checking": "확인하는 중…",
        "update.check.unreachable": "확인하지 못함 · 인터넷 연결 확인",
        "update.check.limited": "GitHub가 바쁨 · 나중에 다시 시도",
        "update.check.invalid": "릴리스 정보를 읽지 못함",
        "update.auto": "업데이트 자동 확인",
        "update.auto.note": "하루 한 번 GitHub에서 확인합니다",
        "update.pre": "사전 릴리스 포함",
        "update.pre.note": "정식 릴리스 전의 시험 버전도 확인합니다",
        "update.later": "나중에",
        "update.again": "다시 시도",
        "update.page": "GitHub에서 보기",
        "update.getting": "받는 중…",
        "update.locked": "녹화가 끝나면 업데이트할 수 있습니다",
        "update.locked.transfer": "복사, 이동이나 자르기가 끝나면 업데이트할 수 있습니다",
        "update.replay": "업데이트하면 녹화 중인 리플레이 장면이 지워집니다",
        "update.err.unreachable": "GitHub에 연결하지 못했습니다. 인터넷 연결을 확인하세요",
        "update.err.limited": "GitHub의 요청 한도를 넘었습니다. 나중에 다시 시도하세요",
        "update.err.invalid": "받은 파일이 검증을 통과하지 못해 업데이트하지 않았습니다",
        "update.err.space": "내장 저장소의 빈 공간이 부족합니다",
        "update.err.changed": "더 새로운 버전이 나와 그 릴리스 노트를 표시합니다",
        "update.err.withdrawn": "이 버전은 더 이상 받을 수 없습니다",
        "update.err.unknown": "업데이트하지 못했습니다",
        "update.err.decky": "업데이트하지 못했습니다. 다운로드 폴더의 ZIP을 Decky 설정의 '개발자' 메뉴에서 설치하세요",
        "update.err.nowhere": "업데이트하지 못했습니다. GitHub에서 ZIP을 받아 Decky 설정의 '개발자' 메뉴에서 설치하세요",
        "dismiss": "닫기",
        "remount": "다시 마운트",
        "toast.saved": "녹화 저장 완료",
        "toast.failed": "녹화 문제 발생",
        "toast.replay": "최근 장면 저장 완료",
        "toast.replay.failed": "리플레이 문제 발생",
        "toast.shot.late": "Steam 스크린샷이 누락됨",
        "toast.shot.late.note": "조금 늦은 장면을 대신 저장했습니다",
        "toast.shot.failed": "스크린샷 문제 발생",
        "toast.shot.failed.note": "HDR 스크린샷을 저장하지 못했습니다",
    },
};

// Layer 4: what the parts of the UI draw with.

// Loosely typed: Steam's components take props their types do not list.
const h = SP_REACT.createElement;
const RECORDING_COLOR = "#ff6b6b";
const IDLE_COLOR = "#9aa4ae";
const ERROR_COLOR = "#ff7a7a";
const WARN_COLOR = "#ffc83d";
const NEW_COLOR = "#1a9fff";
const NOTE = { fontSize: "12px", lineHeight: "16px", color: "#b8bcbf", whiteSpace: "pre-line" };
const FILE_NAME = { fontSize: "12px", lineHeight: "16px", color: "#d6dade", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" };
const CARD = {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    minHeight: "48px",
    padding: "10px 14px",
    borderRadius: "8px",
    boxSizing: "border-box",
};
// Decky's file picker, choosing a folder.
const FOLDER_PICKER = 1;
const DOT = { width: "10px", height: "10px", borderRadius: "50%", flexShrink: 0 };
const LANG = pickLang(steamLocale());
function t(key, values) {
    return translate(STRINGS, LANG, key, values);
}
// A length of the instant replay, in words.
function replayLength(seconds) {
    const { key, values } = lengthText(seconds);
    return t(key, values);
}
// A recording's date and how it was made (recordingLabel), in words.
function recordingName(item, short = false) {
    return recordingLabel(item, { replay: t("replay.clip"), recovered: t("log.recovered"), recoveredReplay: t("replay.clip.recovered"), cut: t("trim.made") }, short);
}
// The Quick Access title class casts a dark 12 px shadow (for the panel header);
// in a modal it darkened whatever sat under the title.
const MODAL_TITLE = { marginBottom: "12px", boxShadow: "none" };
// A camera's shutter: the plugin's icon in Decky's list, and the record button's with
// a red dot.
const SOLID = { fill: "currentColor", stroke: "none" };
const shutter = (dot = "currentColor") => [["circle", { cx: 12, cy: 12, r: 9.5 }], ["circle", { cx: 12, cy: 12, r: 5.6, ...SOLID, fill: dot }]];
// The instant replay's: an arrow winding back around what is recorded.
const REPLAY_ICON = [["path", { d: "M3.4 11.4A8.6 8.6 0 1 1 5.61 17.75", strokeWidth: 2.2 }],
    ["path", { d: "M0.2 11.2h6.4L3.4 15.4z", fill: "currentColor", strokeWidth: 0.8 }], ["circle", { cx: 12, cy: 12, r: 2.6, ...SOLID }]];
// An icon drawn in lines in the text's color, on a 24 px square, from [tag, props] pairs.
function LineIcon({ shapes, size = 20 }) {
    return h("svg", { viewBox: "0 0 24 24", width: size, height: size, fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round", style: { flex: "none", overflow: "visible" } }, shapes.map(([shape, props], key) => h(shape, { key, ...props })));
}
// A turn back, to how it was.
const RESET_SHAPES = [["path", { d: "M4 4v5h5" }], ["path", { d: "M4.6 9A8 8 0 1 1 4 13.5" }]];
// Steam's HDR badge, as its quick settings draw it (2026-12-27).
const HDR_BADGE = {
    background: "linear-gradient(136deg, #81399a 8%, #0094a2 90.05%)", borderRadius: "4px", padding: "2px 8px", color: "#ffffff",
    fontSize: "12px", lineHeight: "20px", fontWeight: 800, letterSpacing: "1px",
};
function HdrBadge() {
    return h("div", { style: HDR_BADGE }, "HDR");
}
// LineIcon with something new to see behind it, which label names: a dot over its corner.
// Its lines are cut away 2 px around the dot, whatever is behind them: a tab, a button,
// or either in focus. size: a CSS length, of which the dot is a share.
function DottedIcon({ shapes, label, color = "#ffc107", size = "20px" }) {
    const share = (of20) => `calc(${size} * ${of20 / 20})`;
    const cut = `radial-gradient(circle ${share(5)} at ${share(19.5)} ${share(3)}, transparent 95%, #000)`;
    return h("div", { style: { position: "relative", display: "flex", flex: "none" } }, h("div", { style: { display: "flex", maskImage: cut, WebkitMaskImage: cut } }, h(LineIcon, { shapes, size })), h("div", { role: "img", "aria-label": label, style: {
            position: "absolute", left: share(16.5), top: 0, width: share(6), height: share(6), borderRadius: "50%", background: color,
        } }));
}
// The mark on a button that opens a list.
function Chevron() {
    return h("svg", { viewBox: "0 0 24 24", width: 18, height: 18, fill: "none", stroke: "currentColor", strokeWidth: 2.5, strokeLinecap: "round", strokeLinejoin: "round", style: { flex: "none", opacity: 0.7 } }, h("path", { d: "M6 9l6 6 6-6" }));
}
const NAMED = ["up", "down", "left", "right", "menu", "view", "qam"];
const buttonLabel = (name) => (NAMED.includes(name) ? t(`button.${name}`) : name.toUpperCase());
// Steam's own pictures of the Deck's buttons: white shapes with the sign cut out. Used
// as a mask, so that they take the text's color, dark on a focused button. The wide
// ones fill less of their square: drawn larger, they are about as tall as the rest.
const WIDE = { steam: "sd_button_steam", qam: "sd_button_aux", menu: "sd_button_menu", view: "sd_button_view" };
const glyphFile = (name) => WIDE[name]
    ?? (/^[lr]3$/.test(name) ? `shared_${name[0]}stick_click`
        : /^[lr]\d$/.test(name) ? `sd_${name}`
            : name.length === 1 ? `shared_button_${name}` : `shared_dpad_${name}`);
// Inline, it sits in a line of text as tall as the line: 16 px in a note, its bottom
// a little under the text's.
function ButtonGlyph({ name, height = 20, inline = false }) {
    const [missing, setMissing] = SP_REACT.useState(false);
    if (missing)
        return h("span", null, buttonLabel(name));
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
function glyphText(text) {
    return h("span", null, ...text.split(/\{(\w+)\}/).map((part, at) => (at % 2 ? h(ButtonGlyph, { name: part, height: 16, inline: true }) : part)));
}

// Layer 5: where focus and scrolling go in the panel as it is rebuilt, and the
// echoed button presses it drops. The Steam behaviour this leans on is listed in
// steam-internals.ts.

// Steam scrolls a newly focused row into view smoothly on its own. The top group
// (status card, record button) scrolls to the very top instead, smoothly, so the
// card is never cut off. Steam's own scroll must stay out of that group: it can
// cancel a smooth scroll and jump at once when the target is far away (measured
// 2026-11-19: 251 -> 805 in one step). "force" with a handler makes Steam call
// only this handler there. No second call after 150 ms (Hangul IME Bridge 1.2.5
// needs one without "force"): here it restarted the smooth scroll near the end
// and dragged out the last 30 px for another 200 ms.
const SCROLL_EDGE_ATTR = "data-screen-recorder-scroll";
// The record card, pinned at the top of the panel, over the Quick Access panel's own
// background. Decky's title bar is transparent and lies over the first ~50 px of the
// scroller, so the pinned block reaches up to the scroller's top edge (padding as
// tall as its resting offset, the same amount of negative margin) and covers what
// scrolls behind the title too. No shadow of its own: at the top it showed under the
// card as a line. The tabs pinned under it bring one.
const PANEL_BACKGROUND = "rgb(14, 20, 27)";
const PINNED_SHADOW = "0 6px 8px -6px rgba(0, 0, 0, 0.6)";
function pinnedTopStyle(offset) {
    return {
        position: "sticky",
        top: 0,
        zIndex: 3,
        paddingTop: `${offset}px`,
        marginTop: `${-offset}px`,
        background: PANEL_BACKGROUND,
    };
}
// The element that scrolls the Quick Access panel; also while all of it fits (any).
function findScroller(element, any = false) {
    const view = element?.ownerDocument?.defaultView;
    for (let node = element?.parentElement; node && view; node = node.parentElement) {
        const overflow = view.getComputedStyle(node).overflowY;
        if ((overflow === "auto" || overflow === "scroll") && (any || node.scrollHeight > node.clientHeight))
            return node;
    }
    return null;
}
// A plain div carries the marker: Steam rewrites the class of its focusable
// nodes when focus moves, but leaves this div alone.
let topGroupElement = null;
// Decky's plugin list and a plugin's page share the Quick Access tab's scroller,
// so the page opened as far down as the list had been scrolled to reach it
// (measured 2026-11-19: 78 px, the status card half hidden).
let panelTop = null;
// Once, at 0 ms, was enough (also in Hangul IME Bridge, user confirmed).
function resetPanelScroll() {
    const timer = setTimeout(() => {
        // Leave it if Steam has put focus on a row below the status card.
        const focused = panelTop?.parentElement?.querySelector(".gpfocus");
        if (focused && !focused.closest(`[${SCROLL_EDGE_ATTR}="top"]`))
            return;
        const scroller = findScroller(panelTop);
        if (scroller)
            scroller.scrollTop = 0;
    }, 0);
    return () => clearTimeout(timer);
}
// B closing a dropdown or a modal reaches the panel once more as it shows again
// (32 and 43 ms after it, measured 2026-11-19), and Decky took it as Back to the
// plugin list. It is dropped as Steam's vgp_oncancel DOM event on the panel's
// div, not with a Focusable around the panel: an extra nav node there changes
// where Steam puts focus back after a modal (AdGuard VPN 0.8.2).
const echoGuarded = new WeakSet();
function dropEchoedBack(event) {
    if (Date.now() - panelShownAt >= MENU_ECHO_MS)
        return;
    // What a Focusable's onCancelButton does when it handles the button.
    event.stopPropagation();
    event.preventDefault();
}
function panelRef(element) {
    panelTop = element;
    if (element && !echoGuarded.has(element)) {
        echoGuarded.add(element);
        element.addEventListener("vgp_oncancel", dropEchoedBack);
    }
}
function ScrollPanel(...children) {
    return h("div", { ref: panelRef }, ...children);
}
// The status card and the record button: focus here shows the top of the panel.
function TopGroup(...children) {
    return h("div", {
        [SCROLL_EDGE_ATTR]: "top",
        ref: (element) => { topGroupElement = element; },
    }, h(DFL.Focusable, {
        "flow-children": "column",
        scrollIntoViewWhenChildFocused: "force",
        fnScrollIntoViewHandler: () => {
            findScroller(topGroupElement)?.scrollTo({ top: 0, behavior: "smooth" });
            return true;
        },
    }, ...children));
}
// The tabs while they are pinned: focus there shows them pinned, with the start of
// their page under them (scrollUp), and not the top of the panel.
function PinnedGroup(scrollUp, ...children) {
    return h("div", { [SCROLL_EDGE_ATTR]: "top" }, h(DFL.Focusable, {
        "flow-children": "column",
        scrollIntoViewWhenChildFocused: "force",
        fnScrollIntoViewHandler: () => {
            scrollUp();
            return true;
        },
    }, ...children));
}
// The saved info and its buttons, with no Focusable around them: as a group,
// Steam put focus back on its first row after the recordings modal instead of
// the button that opened it (measured 2026-11-20).
function ScrollGroup(...children) {
    return h(SP_REACT.Fragment, null, ...children);
}
// A dropdown's menu or a modal hides the Quick Access menu, and the panel is taken
// down and built anew; Steam then focuses something else. The control that opened
// it takes focus back once the page shows.
let menuOpenId = null;
let menuOpenedAt = 0;
// Where the panel was scrolled when that menu or modal opened. The rebuilt panel
// starts at the top; it goes back here before it is first drawn, so it does not
// show the top and then jump.
let menuScrollTop = null;
function forgetMenu() {
    menuOpenId = null;
    menuOpenedAt = 0;
    menuScrollTop = null;
}
// The return from a long modal counts from now.
function restartMenuReturn() {
    menuOpenedAt = Date.now();
}
function notePanelShown() {
    panelShownAt = Date.now();
}
function markMenuOpen(id) {
    menuOpenId = id;
    menuOpenedAt = Date.now();
    menuScrollTop = findScroller(slotElements[id])?.scrollTop ?? null;
}
const MENU_RETURN_MS = 60000;
// Steam itself puts focus back on the opener as the page shows (2 ms after it,
// measured 2026-11-20, once no Focusable wrapped the panel or the saved group);
// this one try is a fallback and changes nothing then.
const FOCUS_SETTLE_MS = 20;
// The press that closes a dropdown's menu reaches the panel once more as it shows
// again; on the dropdown it would open the menu again. No hand presses that soon.
let menuReturnedAt = 0;
const MENU_ECHO_MS = 150;
// The same echo can land on whatever Steam focuses first when the panel shows or
// is built anew, which is the record button; in a game it came later than
// MENU_ECHO_MS and started a recording. The record button ignores presses this
// soon after the panel shows, mounts or gets a dropdown's focus back.
let panelShownAt = 0;
const RECORD_GUARD_MS = 150;
const slotElements = {};
// The A that opens a dropdown or a modal can reach it once more as it appears and
// press what it focused first (closing the menu on its current choice, pausing the
// player). As in AdGuard VPN 0.8.2: an A within 150 ms of the menu or modal
// appearing is dropped, caught first in the page it is drawn in. B and touch are
// left alone; the B that closes one is handled on the panel's side.
let modalShownAt = 0;
const OPEN_ECHO_MS = 150;
const OPEN_GUARD_MS = 1500;
function markModalShown() {
    modalShownAt = Date.now();
}
function guardOpenEcho() {
    let page;
    try {
        page = DFL.findSP?.()?.document;
    }
    catch {
        page = null;
    }
    if (!page)
        return;
    modalShownAt = Date.now();
    const dropEcho = (event) => {
        if (Date.now() - modalShownAt >= OPEN_ECHO_MS)
            return;
        event.stopPropagation();
        event.preventDefault();
    };
    page.addEventListener("vgp_onok", dropEcho, true);
    // Long enough for the menu or modal to appear; the check above does the timing.
    setTimeout(() => page.removeEventListener("vgp_onok", dropEcho, true), OPEN_GUARD_MS);
}
// Steam's ConfirmModal; this notes when it appears and passes everything on.
function GuardedConfirmModal(props) {
    SP_REACT.useEffect(markModalShown, []);
    return h(DFL.ConfirmModal, props);
}
// The rebuilt panel starts at the top. Steam scrolls to a row only when focus
// moves to it; when Steam has already put focus back on this row by position,
// TakeFocus changes nothing and the row stayed out of sight (measured
// 2026-11-19: scrollTop 0 after TakeFocus on the focused row, 546 when focus
// came from the record button).
function showInPanel(element) {
    const scroller = findScroller(element);
    if (!element || !scroller)
        return;
    const box = element.getBoundingClientRect();
    const view = scroller.getBoundingClientRect();
    if (box.top >= view.top && box.bottom <= view.bottom)
        return;
    element.scrollIntoView({ block: "center", behavior: "auto" });
}
// Once the page shows, Steam picks where focus goes; this comes just after it.
function focusOnceShown(element) {
    const page = element?.ownerDocument;
    if (!page)
        return undefined;
    let timer = null;
    const focusSoon = () => {
        menuReturnedAt = Date.now();
        panelShownAt = Date.now();
        timer = setTimeout(() => {
            takeSteamFocus(element);
            showInPanel(element);
        }, FOCUS_SETTLE_MS);
    };
    const onShown = () => {
        if (page.visibilityState !== "visible")
            return;
        page.removeEventListener("visibilitychange", onShown);
        focusSoon();
    };
    if (page.visibilityState === "visible")
        focusSoon();
    else
        page.addEventListener("visibilitychange", onShown);
    return () => {
        page.removeEventListener("visibilitychange", onShown);
        clearTimeout(timer);
    };
}
// What a dropdown's slot is called, for the panel's styles.
const MENU_SLOT = "sr-menu";
// Wraps a control so it can get focus back. For a dropdown, a press is taken as
// opening its menu, and the echoed press after the menu closes is dropped.
function Slot({ id, menu, children }) {
    const onClickCapture = menu ? (event) => {
        if (Date.now() - menuReturnedAt < MENU_ECHO_MS) {
            event.stopPropagation();
            event.preventDefault();
            return;
        }
        markMenuOpen(id);
        guardOpenEcho();
    } : undefined;
    return h("div", { ref: (element) => { slotElements[id] = element; }, className: menu ? MENU_SLOT : undefined, onClickCapture }, children);
}

// Layer 6: the log, as the backend tells it (read_log in main.py): how recent recordings
// were made and what went wrong, in words rather than the log file's lines.

const GOOD_COLOR = "#8bc34a";
const CSS = `
.sr-log { box-sizing: border-box; padding: 10px 12px; margin-bottom: 8px; border-radius: 4px; background: rgba(255, 255, 255, 0.05); border-left: 3px solid transparent; }
.sr-log.gpfocus { background: rgba(255, 255, 255, 0.1); }`;
// Why, in words: the log's own only where they say something not known here.
function reasonLines(reason) {
    if (reason?.code)
        return [t("log.reason", { reason: t(`log.reason.${reason.code}`) })];
    return reason?.detail ? [t("log.detail", { detail: reason.detail })] : [];
}
// What a card says: the state and its color, the lines under it, and whether it is one of
// the problems. running: the newest recording has not ended yet.
function describe(entry, running = false) {
    const card = (state, color, lines = []) => ({ state: t(`log.${state}`), color, lines, problem: color !== GOOD_COLOR });
    if (entry.kind === "start")
        return card("start", ERROR_COLOR, [...(entry.code === "start_failed" ? [] : [t(`err.${entry.code}`)]), ...reasonLines(entry.reason)]);
    const lines = (entry.problems ?? []).flatMap((problem) => [t(`err.${problem.code}`), ...reasonLines(problem.reason)]);
    // All these two can have is where they were saved instead (ELSEWHERE_CODES).
    if (entry.kind === "replay")
        return card("saved", GOOD_COLOR, lines);
    if (entry.kind === "recovered")
        return card("recovered", GOOD_COLOR, [t("log.recovered.note"), ...lines]);
    if (entry.kind === "recover_failed")
        return card("recover_failed", ERROR_COLOR, [t("log.recover_failed.note")]);
    if (entry.kind === "transfer")
        return card("problem", ERROR_COLOR, [t("log.transfer_failed")]);
    if (entry.kind === "problem") {
        return card("problem", ERROR_COLOR, entry.code === "mount_failed" ? [t("drive.mount_failed")]
            : entry.code === "shot_failed" ? [t("toast.shot.failed.note"), ...reasonLines(entry.reason)]
                : entry.code ? [t(`err.${entry.code}`), ...reasonLines(entry.reason)] : [t("log.unknown"), t("log.detail", { detail: entry.detail })]);
    }
    const { fallback, problems } = entry;
    if (fallback) {
        const why = reasonLines(fallback.reason);
        lines.push(t(`log.way.${fallback.way}`), ...(why.length ? why : [t("log.reason", { reason: t("log.reason.unknown") })]));
    }
    if (entry.result === "failed")
        return card("failed", ERROR_COLOR, lines);
    if (entry.result === "open" && !running)
        return card("open", WARN_COLOR, lines);
    if (fallback)
        return card(fallback.way === "switched" ? "switched" : "fallback", WARN_COLOR, lines);
    if (entry.result === "open")
        return { ...card("recording", problems.length ? WARN_COLOR : IDLE_COLOR, lines), problem: !!problems.length };
    // Sleep and FAT32's limit end a recording as they should.
    if (problems.some((problem) => !SAVED_NOTES.includes(problem.code)))
        return card("partly", WARN_COLOR, lines);
    return card("saved", GOOD_COLOR, lines);
}
function Card({ entry, shown }) {
    const { day, clock } = logTime(entry.time, new Date());
    const when = `${["today", "yesterday"].includes(day) ? t(`log.${day}`) : day} ${clock}`;
    const recording = entry.kind === "recording";
    const about = recording ? [`${entry.width}×${entry.height}`, `${entry.fps} FPS`,
        entry.hdr10 ? "HDR" : entry.hdr && entry.hdr !== "external_sdr" ? "HDR → SDR" : "SDR", durationLabel(entry.seconds)].filter(Boolean).join(" · ") : "";
    return h(DFL.Focusable, { className: "sr-log", focusable: true, style: { borderLeftColor: shown.color } }, h("div", { style: { display: "flex", justifyContent: "space-between", gap: "12px", fontSize: "14px", lineHeight: "20px" } }, h("div", { style: { color: "#fff" } }, when + (recording ? ` · ${t(`method.${entry.method}`)}` : "")), h("div", { style: { color: shown.color, textAlign: "right" } }, shown.state)), about ? h("div", { style: NOTE }, about) : null, entry.file ? h("div", { style: { ...FILE_NAME, color: NOTE.color } }, entry.file) : null, ...shown.lines.map((line, key) => h("div", { key, style: { ...NOTE, color: "#dcdedf", marginTop: key ? 0 : "4px", overflowWrap: "anywhere" } }, line)));
}
function LogModal({ data, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const [problems, setProblems] = SP_REACT.useState(false);
    const entries = data?.entries ?? [];
    const newest = entries.find((entry) => entry.kind === "recording");
    const cards = entries.map((entry, key) => ({ key, entry, shown: describe(entry, data.recording && entry === newest) }));
    const left = problems ? cards.filter((card) => card.shown.problem) : cards;
    return h(DFL.ModalRoot, { closeModal }, h("style", null, CSS), h("div", { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", marginBottom: "8px" } }, h("div", { className: DFL.staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: 0, paddingLeft: 0 } }, t("log")), entries.length ? h(DFL.Focusable, null, h(DFL.DialogButton, {
        style: { width: "auto", minWidth: "120px", height: "36px", minHeight: 0, padding: "0 14px" },
        onClick: () => setProblems(!problems),
    }, t(problems ? "log.all" : "log.problems"))) : null), newest ? h("div", { style: { ...NOTE, marginBottom: "10px", color: newest.fallback ? WARN_COLOR : NOTE.color } }, t(newest.fallback ? "log.now.fallback" : "log.now.usual")) : null, left.length ? null : h("div", { style: NOTE }, t(entries.length ? "log.empty.problems" : "log.empty")), ...left.map(({ key, entry, shown }) => h(Card, { key, entry, shown })), left.length ? h("div", { style: NOTE }, t("log.kept")) : null);
}
function openLog() {
    getLog().then((data) => {
        guardOpenEcho();
        DFL.showModal(h(LogModal, { data }));
    }).catch(() => { });
}

// Layer 5: cutting a part out of the recording in the player: what the controller and
// touch do meanwhile, the bar it is chosen on, and saving it as a recording of its own.

// The bar's room under the video, which the video gives up: the times, clear of the picture,
// and the handles.
const TRIM_BAR_HEIGHT = 50;
const TIME_TOP = 8;
const HANDLE_TOP = 26;
const BAR_TOP = HANDLE_TOP + 6;
// Held down for this many steps, a handle goes through the whole recording in as many more.
const HELD_AFTER = 5;
const HELD_STEPS = 60;
// Steps this close together count as held where Steam does not say so.
const HELD_MS = 350;
// Into the first picture of the part and back into its last one: at the time between two,
// either may be shown.
const INTO_PICTURE_SEC = 0.004;
// L1 and R1. Steam tells of them once, and as they are let go of: held down, they are gone on
// with here, as fast as Steam does with left and right (measured 2026-12-31).
const LOOK_SEC = 2;
const LOOK_HELD_MS = 400;
const LOOK_AGAIN_MS = 50;
// Asked for this often until it is saved, where no event tells.
const SAVE_ASK_MS = 1000;
// trim is null, or the part chosen so far: of which recording, its keyframes and length,
// start, end, the side the controller is on, held once A has taken hold of it (where both were
// before, for B), at the place looked at with L1 and R1 away from the handles (null: none), and
// what goes on. confirm(trim, save) asks first; onSaved(name) shows the new recording and
// resolves then.
function useTrim(video, holder, transfer, confirm, onSaved) {
    const [trim, setTrim] = SP_REACT.useState(null);
    // As it is now: more than one press can come before the next drawing.
    const now = SP_REACT.useRef(null);
    const change = (more) => {
        now.current = more && { ...now.current, ...more };
        setTrim(now.current);
    };
    // The picture at the handle that moves. One seek at a time: the last place asked for
    // meanwhile is next, the ones between are left out.
    const wanted = SP_REACT.useRef(null);
    const seekOn = () => {
        const element = video.current;
        if (!element || wanted.current === null || element.seeking)
            return;
        element.currentTime = wanted.current;
        wanted.current = null;
    };
    const show = (seconds) => {
        wanted.current = Math.min(Math.max(seconds, INTO_PICTURE_SEC), now.current.duration - INTO_PICTURE_SEC);
        seekOn();
    };
    const showHandle = () => {
        const { start, end, side } = now.current;
        show(side === "start" ? start + INTO_PICTURE_SEC : end - INTO_PICTURE_SEC);
    };
    // What to say where it cannot be cut, "" once it is being cut. shown: whether the player
    // still shows it as the answer comes; else nothing comes of it.
    const begin = (item, shown = () => true) => trimPoints(item.name).then((points) => {
        if (!shown())
            return "";
        if (!(points?.duration > 1))
            return "trim.cannot";
        video.current?.pause();
        change({ name: item.name, size: item.size, ...points, start: points.keys[0], end: points.duration, side: "start", held: null, at: null, playing: false, saving: false, job: null, error: "" });
        showHandle();
        return "";
    }, () => (shown() ? "trim.cannot" : ""));
    // The window it was chosen in gives focus back to what opened it, which is hidden now.
    const on = !!trim;
    SP_REACT.useEffect(() => {
        if (!on)
            return;
        takeSteamFocus(holder.current);
        const timer = setTimeout(() => takeSteamFocus(holder.current), 200);
        return () => clearTimeout(timer);
    }, [on]);
    const head = SP_REACT.useRef(null);
    // Stopped, it stays there; at its end, back to the handle.
    const stop = (ended = false) => {
        const element = video.current;
        element?.pause();
        change({ playing: false, at: ended || !element ? null : element.currentTime });
        if (now.current.at === null)
            showHandle();
    };
    const preview = () => {
        const element = video.current;
        if (!element || now.current.saving)
            return;
        if (now.current.playing) {
            stop();
            return;
        }
        const { start, end, at } = now.current;
        wanted.current = null;
        element.currentTime = at !== null && at >= start && at < end - INTO_PICTURE_SEC ? at : start;
        change({ playing: true, held: null, at: null });
        element.play().catch(() => now.current?.playing && stop());
    };
    const playing = !!trim?.playing;
    SP_REACT.useEffect(() => {
        const view = holder.current?.ownerDocument.defaultView;
        if (!playing || !view)
            return;
        let frame = 0;
        const follow = () => {
            if (!now.current)
                return;
            const element = video.current;
            if (!element || element.ended || element.currentTime >= now.current.end) {
                stop(true);
                return;
            }
            if (head.current)
                head.current.style.left = `${100 * element.currentTime / now.current.duration}%`;
            frame = view.requestAnimationFrame(follow);
        };
        frame = view.requestAnimationFrame(follow);
        return () => view.cancelAnimationFrame(frame);
    }, [playing]);
    const place = (cut) => {
        if (now.current.playing)
            video.current?.pause();
        change({ ...cut, at: null, playing: false, error: "" });
        showHandle();
    };
    const run = SP_REACT.useRef({ by: 0, at: 0, count: 0 }).current;
    // A step, or much further once it is held down.
    const move = (by, repeated) => {
        const at = Date.now();
        const goesOn = run.by === by && (repeated ?? at - run.at < HELD_MS);
        Object.assign(run, { by, at, count: goesOn ? run.count + 1 : 0 });
        place(moveCut(now.current, by * (run.count >= HELD_AFTER ? now.current.duration / HELD_STEPS : 1e-3)));
    };
    // While it plays, within the part.
    const seek = (by) => {
        const { start, end } = now.current;
        const from = wanted.current ?? video.current?.currentTime ?? start;
        show(Math.min(Math.max(from + by * SEEK_SECONDS, start), end));
    };
    // The held handle, or only what is shown, of all of the recording; whether it went further.
    const look = (by) => {
        const { saving, playing, held, at, side, start, end, duration } = now.current;
        if (saving || playing)
            return false;
        if (held) {
            place(moveCut(now.current, by));
            return now.current[side] !== (side === "start" ? start : end);
        }
        const from = at ?? (side === "start" ? start : end);
        const next = Math.min(Math.max(from + by, 0), duration);
        change({ at: next, error: "" });
        show(next);
        return next !== from;
    };
    const lookTimer = SP_REACT.useRef(undefined);
    const letGo = () => clearTimeout(lookTimer.current);
    SP_REACT.useEffect(() => letGo, []);
    // Until it is let go of, there is no further to go, or anything else is done, another of
    // these too. Where focus has gone elsewhere, nothing tells of the letting go.
    const lookOn = (by, count = 0) => {
        if (!look(by * (count >= HELD_AFTER ? Math.max(LOOK_SEC, now.current.duration / HELD_STEPS) : LOOK_SEC)))
            return;
        const after = now.current;
        lookTimer.current = setTimeout(() => {
            if (now.current === after && holder.current?.ownerDocument.hasFocus())
                lookOn(by, count + 1);
        }, count ? LOOK_AGAIN_MS : LOOK_HELD_MS);
    };
    const choose = (side) => { if (!now.current.saving)
        place({ side }); };
    // A takes hold of the handle and lets go of it where it is, B back where it was.
    const hold = () => {
        const { saving, held, start, end } = now.current;
        if (!saving)
            place({ held: held ? null : { start, end } });
    };
    const putBack = () => place({ ...now.current.held, held: null });
    // From touch or the mouse: the handle nearest to where it went down.
    const put = (seconds, first) => {
        if (now.current.saving)
            return;
        const side = first ? cutSide(now.current, seconds) : now.current.side;
        place({ side, held: null, ...setCut({ ...now.current, side }, seconds) });
    };
    const ended = (job) => {
        if (!job || now.current?.job !== job.id || job.running)
            return;
        change({ job: null });
        wanted.current = null;
        if (job.done)
            onSaved(job.name).catch(() => { }).then(() => change(null));
        else
            change({ saving: false, error: job.cancelled ? "" : "trim.failed" });
    };
    const save = () => {
        if (now.current.saving || isWhole(now.current))
            return;
        if (now.current.playing)
            stop();
        letGo();
        confirm(now.current, saveNow);
    };
    const saveNow = () => {
        // Left meanwhile, or asked twice.
        if (!now.current || now.current.saving)
            return;
        const { name, start, end } = now.current;
        change({ saving: true, held: null, error: "" });
        trimRecording(name, start, end).then((started) => {
            // B was pressed before there was anything to stop.
            if (!now.current?.saving) {
                if (!started?.error)
                    cancelTransfer().catch(() => { });
            }
            else if (started?.error)
                change({ saving: false, error: started.error === "transfer_no_space" ? "trim.no_space" : started.error === "transfer_busy" ? "transfer.busy" : "trim.failed" });
            else {
                change({ job: started.id });
                getState().then((state) => ended(state?.transfer)).catch(() => { });
            }
        }).catch(() => now.current?.saving && change({ saving: false, error: "trim.failed" }));
    };
    const job = trim?.job ?? null;
    SP_REACT.useEffect(() => ended(transfer), [job, transfer?.id, transfer?.running]);
    SP_REACT.useEffect(() => {
        if (job === null)
            return;
        const timer = setInterval(() => getState().then((state) => {
            // The plugin has begun anew meanwhile, and knows of no such job.
            if (state && now.current?.job === job && state.transfer?.id !== job)
                change({ saving: false, job: null, error: "trim.failed" });
            else
                ended(state?.transfer);
        }).catch(() => { }), SAVE_ASK_MS);
        return () => clearInterval(timer);
    }, [job]);
    // B: the handle back, or back to the player, or to choosing while it is being saved.
    const cancel = () => {
        if (now.current.job !== null) {
            cancelTransfer().catch(() => { });
            return;
        }
        if (now.current.held) {
            putBack();
            return;
        }
        video.current?.pause();
        wanted.current = null;
        change(null);
    };
    const isHeld = !!trim?.held;
    // Pressed again before the next drawing, B has left already.
    const during = (act) => (...given) => (now.current ? act(...given) : true);
    const press = { preview: during(preview), save: during(save), cancel: during(cancel), choose: during(choose), hold: during(hold), put: during(put) };
    // The video's Focusable while a part is chosen: nothing else has focus then.
    const props = {
        onActivate: press.hold,
        onOKActionDescription: t(isHeld ? "trim.done" : "trim.adjust"),
        onGamepadDirection: during((event) => {
            const { button, is_repeat } = event?.detail ?? {};
            const by = button === DFL.GamepadButton.DIR_LEFT ? -1 : button === DFL.GamepadButton.DIR_RIGHT ? 1 : 0;
            if (by && now.current.playing)
                seek(by);
            else if (by && now.current.held)
                move(by, is_repeat);
            else if (by)
                choose(by < 0 ? "start" : "end");
            return true;
        }),
        onButtonDown: during((event) => {
            const { button, is_repeat } = event?.detail ?? {};
            if (is_repeat)
                return;
            if (button === DFL.GamepadButton.BUMPER_LEFT)
                lookOn(-1);
            else if (button === DFL.GamepadButton.BUMPER_RIGHT)
                lookOn(1);
        }),
        onButtonUp: (event) => {
            const button = event?.detail?.button;
            if (button === DFL.GamepadButton.BUMPER_LEFT || button === DFL.GamepadButton.BUMPER_RIGHT)
                letGo();
        },
        onOptionsButton: isHeld ? undefined : press.preview,
        onOptionsActionDescription: isHeld ? undefined : t(playing ? "trim.stop" : "trim.preview"),
        onSecondaryButton: isHeld ? undefined : press.save,
        onSecondaryActionDescription: isHeld ? undefined : t("trim.save"),
        onCancelActionDescription: t(isHeld ? "trim.revert" : "transfer.cancel"),
        onCancelButton: (event) => {
            event?.stopPropagation?.();
            press.cancel();
            return true;
        },
    };
    return { trim, begin, props, seekOn, press, head, percent: transfer?.id === job && transfer?.running ? transfer.percent : 0 };
}
// "0:33.0 · about 64 MB", in place of the player's count.
function trimLength(trim) {
    return t("trim.length", { length: trimTime(trim.end - trim.start), ...aboutSize(Math.max(trim.size * (trim.end - trim.start) / trim.duration, 1024 ** 2)) });
}
// Wide enough for a time past an hour; the two never cover each other.
const TIME_WIDTH = 56;
// This close to an end of the bar, a time is in line with that end.
const AT_EDGE = 0.1;
const TIME = { position: "absolute", top: `${TIME_TOP}px`, width: `${TIME_WIDTH}px`, fontSize: "12px", lineHeight: "14px", fontVariantNumeric: "tabular-nums", pointerEvents: "none" };
const HANDLE = { position: "absolute", top: `${HANDLE_TOP}px`, width: "8px", height: "24px", borderRadius: "3px", pointerEvents: "none" };
// All of the recording, what is kept in blue between two handles. The one the controller is on
// is marked, with its time in white; held, it is blue between two arrows, faint where it
// goes no further.
function TrimBar({ trim, put, head }) {
    const { start, end, duration, side, at: looked } = trim;
    const dragging = SP_REACT.useRef(false);
    const percent = (seconds) => `${100 * seconds / duration}%`;
    const at = (event) => {
        const { left, width } = event.currentTarget.getBoundingClientRect();
        return (event.clientX - left) / width * duration;
    };
    const goes = (by) => { const { [side]: to } = moveCut(trim, by * 1e-3); return to !== trim[side]; };
    // The time of the place looked at is shown in place of one it would be over.
    const near = (seconds) => looked !== null && Math.abs(looked - seconds) < 1.5 * AT_EDGE * duration;
    const lift = () => { dragging.current = false; };
    const time = (which, seconds, left) => h("div", { style: {
            ...TIME, left, textAlign: (which === "start") === (seconds > AT_EDGE * duration && seconds < (1 - AT_EDGE) * duration) ? "right" : "left", color: which === side ? "#ffffff" : NOTE.color, fontWeight: which === side ? "bold" : "normal",
        } }, trimTime(seconds));
    const handle = (which, seconds) => h("div", { style: {
            ...HANDLE, left: percent(seconds), marginLeft: which === "start" ? "-8px" : 0, background: which !== side ? "#dfe3e6" : trim.held ? "#1a9fff" : "#ffffff",
            outline: which === side ? "2px solid #ffffff" : "none", outlineOffset: trim.held ? 0 : "2px",
        } }, trim.held && which === side ? h("svg", { viewBox: "0 0 44 14", width: 44, height: 14, fill: "#ffffff", style: { position: "absolute", top: "5px", left: "-18px" } }, ...[["M8 1v12L1 7z", -1], ["M36 1v12l7-6z", 1]].map(([d, by]) => h("path", { key: by, d, opacity: goes(by) ? 1 : 0.3 }))) : null);
    return h("div", {
        // Beyond the bar's ends too, where a handle is at one.
        style: { position: "relative", height: `${TRIM_BAR_HEIGHT}px`, touchAction: "none", cursor: "pointer" },
        onPointerDown: (event) => {
            event.preventDefault();
            event.currentTarget.setPointerCapture?.(event.pointerId);
            dragging.current = true;
            put(at(event), true);
        },
        onPointerMove: (event) => { if (dragging.current)
            put(at(event), false); },
        onPointerUp: lift,
        onPointerCancel: lift,
    }, near(start) ? null : time("start", start, `min(max(0px, ${percent(start)} - ${TIME_WIDTH}px), 100% - ${2 * TIME_WIDTH + 8}px)`), near(end) ? null : time("end", end, `min(max(${TIME_WIDTH + 8}px, ${percent(end)}), 100% - ${TIME_WIDTH}px)`), h("div", { style: { position: "absolute", top: `${BAR_TOP}px`, left: 0, right: 0, height: "12px", borderRadius: "6px", background: "#3d4450", pointerEvents: "none" } }), h("div", { style: { position: "absolute", top: `${BAR_TOP}px`, left: percent(start), width: percent(end - start), height: "12px", background: "#1a9fff", pointerEvents: "none" } }), looked !== null ? h("div", { style: { ...TIME, left: `min(max(0px, ${percent(looked)} - ${TIME_WIDTH / 2}px), 100% - ${TIME_WIDTH}px)`, textAlign: looked < AT_EDGE / 2 * duration ? "left" : looked > (1 - AT_EDGE / 2) * duration ? "right" : "center", color: "#ffffff", fontWeight: "bold" } }, trimTime(looked)) : null, trim.playing || looked !== null ? h("div", { ref: trim.playing ? head : null, style: { position: "absolute", top: `${BAR_TOP - 4}px`, left: percent(looked ?? start), width: "2px", height: "20px", marginLeft: "-1px", background: "#ffffff", pointerEvents: "none" } }) : null, handle("start", start), handle("end", end));
}
// The buttons as they are now, each pressed by touch too; or how saving goes.
function TrimKeys({ trim, press, percent }) {
    const key = (names, label, onClick, off = false) => h("span", {
        key: label, onClick: off ? undefined : onClick,
        style: { display: "inline-flex", alignItems: "center", gap: "4px", whiteSpace: "nowrap", padding: "4px 0", margin: "-4px 0", opacity: off ? 0.4 : 1, cursor: onClick && !off ? "pointer" : "default" },
    }, ...names.map((name) => h(ButtonGlyph, { key: name, name, height: 18 })), h("span", null, t(label)));
    const other = trim.side === "start" ? "end" : "start";
    const keys = trim.saving ? [h("span", { key: "saving" }, percent ? `${t("trim.saving")} ${percent}%` : t("trim.saving")), key(["b"], "transfer.cancel", press.cancel)]
        : trim.held ? [key(["left", "right"], `trim.move.${trim.side}`), key(["l1", "r1"], "trim.seek"), key(["a"], "trim.done", press.hold), key(["b"], "trim.revert", press.cancel)]
            : [trim.playing ? key(["left", "right"], "player.seek") : key(["left", "right"], "trim.side", () => press.choose(other)),
                trim.playing ? null : key(["l1", "r1"], "trim.seek"),
                trim.playing ? null : key(["a"], "trim.adjust", press.hold),
                key(["y"], trim.playing ? "trim.stop" : "trim.preview", press.preview),
                key(["x"], "trim.save", press.save, isWhole(trim)),
                key(["b"], "transfer.cancel", press.cancel)];
    return h("div", { style: { display: "flex", alignItems: "center", flexWrap: "wrap", columnGap: "14px", rowGap: "2px", fontVariantNumeric: "tabular-nums" } }, ...keys);
}

// Layer 6: the player, the delete confirmation, and copying or moving recordings.
// Recording list and player. The backend serves the files on 127.0.0.1 (Steam's
// pages cannot open local files); Steam's browser engine plays the H.264/AAC MP4s.
// HTMLMediaElement's MediaError.MEDIA_ERR_DECODE.
const MEDIA_ERR_DECODE = 3;
// Asks first; resolves with the remaining items once the file is gone.
function confirmDelete(item, onDeleted) {
    guardOpenEcho();
    DFL.showModal(h(GuardedConfirmModal, {
        strTitle: t("delete.title"),
        strDescription: t("delete.body", { name: item.name }),
        strOKButtonText: t("delete"),
        onOK: () => deleteRecording(item.name).then((result) => onDeleted(result?.items)).catch(() => { }),
    }));
}
// Asks before the part chosen of a recording is saved: as another file, not in its place.
function confirmTrim(trim, save) {
    guardOpenEcho();
    DFL.showModal(h(GuardedConfirmModal, {
        strTitle: t("trim.save.title"),
        strDescription: h("div", null, h("div", { style: { fontVariantNumeric: "tabular-nums" } }, `${trimTime(trim.start)} – ${trimTime(trim.end)} (${trimLength(trim)})`), h("div", null, t("trim.save.body"))),
        strOKButtonText: t("trim.save"),
        onOK: save,
    }));
}
const FSTYPE_NAMES = { exfat: "exFAT", vfat: "FAT32", ntfs: "NTFS", ntfs3: "NTFS" };
const gb = (bytes) => (bytes / 1024 ** 3).toFixed(1);
// The drives to pick a folder on: the internal one, then each microSD card or
// USB drive, whose top is hard to find by browsing from the home folder. Game
// mode mounts only ext4 ones; the others (exFAT and the like) are mounted here
// when picked.
const DRIVES_WIDTH = 500;
// The internal drive as a disk, a microSD card as a card with a cut corner, a USB
// drive as a stick.
const DRIVE_ICONS = {
    internal: [["rect", { x: 3, y: 5, width: 18, height: 14, rx: 2.5 }], ["path", { d: "M3 13.5h18" }],
        ["circle", { cx: 17, cy: 16.3, r: 1.2, fill: "currentColor", stroke: "none" }]],
    sd: [["path", { d: "M9 2.5h8.5a2 2 0 0 1 2 2v15a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2V7z" }], ["path", { d: "M10 6.5v3M13 6.5v3M16 6.5v3" }]],
    usb: [["rect", { x: 6.5, y: 9, width: 11, height: 12.5, rx: 2 }], ["path", { d: "M8.5 9V3h7v6M10.5 5.5v1M13.5 5.5v1" }]],
};
// A drive as a button: its icon and what it is at the left, cut short where long,
// side at the right.
function DriveButton({ drive, side, disabled, onClick }) {
    return h(DFL.DialogButton, {
        style: { display: "flex", alignItems: "center", gap: "10px", marginBottom: "8px" },
        disabled,
        onClick,
    }, h(LineIcon, { shapes: DRIVE_ICONS[drive.kind || "internal"] ?? DRIVE_ICONS.internal }), h("span", { style: { flex: "1 1 auto", minWidth: 0, textAlign: "left", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }, drive.kind ? `${t(`drive.${drive.kind}`)} · ${drive.name}` : t("drive.internal")), side ? h("span", { style: { color: "#8b929a", flexShrink: 0, whiteSpace: "nowrap" } }, side) : null);
}
const freeSpace = (bytes) => (bytes !== null && bytes !== undefined ? t("free", { gb: gb(bytes) }) : "");
function DriveModal({ drives, onPick, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const title = SP_REACT.useRef(null);
    SP_REACT.useLayoutEffect(() => narrowDialog(title.current, DRIVES_WIDTH), []);
    const [mounting, setMounting] = SP_REACT.useState("");
    const [notice, setNotice] = SP_REACT.useState("");
    const choose = (start) => {
        onPick(start);
        closeModal?.();
    };
    const mount = (drive) => {
        if (mounting)
            return;
        setMounting(drive.device);
        setNotice("");
        mountDrive(drive.device).then((result) => {
            if (result?.path)
                choose(result.path);
            else
                setNotice(t("drive.mount_failed"));
        }).catch(() => setNotice(t("drive.mount_failed"))).finally(() => setMounting(""));
    };
    const button = (drive, side, onClick) => h(DriveButton, { drive, side, disabled: !!mounting, onClick });
    const unmounted = drives.unmounted ?? [];
    return h(DFL.ModalRoot, { closeModal }, h("div", { ref: title, className: DFL.staticClasses.Title, style: MODAL_TITLE }, t("drive.title")), h(DFL.Focusable, { "flow-children": "column" }, button({}, freeSpace(drives.internal?.free), () => choose(drives.internal?.start)), ...(drives.drives ?? []).map((drive) => button(drive, freeSpace(drive.free), () => choose(drive.start))), ...unmounted.map((drive) => button(drive, mounting === drive.device ? t("drive.mounting") : t("drive.unmounted", { fstype: FSTYPE_NAMES[drive.fstype] ?? String(drive.fstype).toUpperCase() }), () => mount(drive)))), notice ? h("div", { style: { ...NOTE, color: ERROR_COLOR } }, notice)
        : drives.drives?.length || unmounted.length ? null : h("div", { style: NOTE }, t("drive.none")));
}
// Asks for the drive, then opens Decky's folder picker on it: on the last folder
// when that is on the drive, else at its top. Resolves with the folder, or null
// when either was closed.
function pickFolder(start) {
    if (!openFilePicker)
        return Promise.resolve(null);
    return listDrives(start).then((drives) => new Promise((resolve) => {
        let picked = false;
        guardOpenEcho();
        DFL.showModal(h(DriveModal, {
            drives,
            onPick: (from) => {
                picked = true;
                guardOpenEcho();
                fitFilePicker(openFilePicker(FOLDER_PICKER, from, false, true))
                    .then((result) => resolve(result?.realpath || result?.path || null))
                    .catch(() => resolve(null));
            },
        }), undefined, { fnOnClose: () => { if (!picked)
                resolve(null); } });
    })).catch(() => null);
}
// Safely removing a card or USB drive: pressing it here does, so a drive is always
// named before it goes. Closed meanwhile, a toast tells how it ended.
function RemoveModal({ drives, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const title = SP_REACT.useRef(null);
    SP_REACT.useLayoutEffect(() => narrowDialog(title.current, DRIVES_WIDTH), []);
    const shown = SP_REACT.useRef(true);
    SP_REACT.useEffect(() => () => { shown.current = false; }, []);
    const [removing, setRemoving] = SP_REACT.useState("");
    const [removed, setRemoved] = SP_REACT.useState("");
    const [error, setError] = SP_REACT.useState("");
    const remove = (drive) => {
        if (removing)
            return;
        setRemoving(drive.disk);
        setError("");
        removeDrive(drive.disk).then((result) => result?.error ?? "", () => "failed").then((code) => {
            const name = drive.name;
            if (!shown.current) {
                toaster?.toast?.({ title: t("remove"), body: t(code ? "remove.failed" : "remove.done", { name }) });
            }
            else if (code) {
                setRemoving("");
                setError(t(`remove.err.${code}`, { name }));
            }
            else {
                setRemoving("");
                setRemoved(name);
            }
        });
    };
    const note = (color, text) => h("div", { style: color ? { ...NOTE, color } : NOTE }, text);
    const games = drives.filter((drive) => drive.games);
    return h(DFL.ModalRoot, { closeModal }, h("div", { ref: title, className: DFL.staticClasses.Title, style: MODAL_TITLE }, t("remove")), removed ? h(DFL.Focusable, { key: "removed", "flow-children": "column" }, h("div", { style: { margin: "4px 0 16px" } }, t("remove.done", { name: removed })), h(DFL.DialogButton, { autoFocus: true, onClick: () => closeModal?.() }, t("ok")))
        : h(DFL.Focusable, { key: "drives", "flow-children": "column" }, h("div", { style: { ...NOTE, marginBottom: "8px" } }, t(removing ? "remove.wait" : "remove.body")), ...drives.map((drive) => h(DriveButton, {
            key: drive.disk, drive, disabled: !!removing,
            side: removing === drive.disk ? t("remove.removing") : freeSpace(drive.free),
            onClick: () => remove(drive),
        })), ...games.map((drive) => note(WARN_COLOR, t("remove.games", { name: drive.name }))), error ? note(ERROR_COLOR, error) : null, drives.length ? null : note(undefined, t("drive.none"))));
}
// Resolves once the drives are listed and the modal is up; onClose as it closes.
function openRemoveDrive(onClose) {
    return removableDrives().then((drives) => {
        guardOpenEcho();
        DFL.showModal(h(RemoveModal, { drives: drives ?? [] }), undefined, { fnOnClose: onClose });
    }).catch(() => { });
}
// Picks a folder and copies or moves names there in the background, showing
// its progress. Resolves with the job's id and "" when it started, why it did
// not, or null when no folder was picked.
function chooseTransfer(names, mode, start) {
    if (!names.length)
        return Promise.resolve(null);
    return pickFolder(start).then((folder) => {
        if (!folder)
            return null;
        return transferRecordings(names, folder, mode).then((result) => {
            const error = result?.error ?? "";
            if (!error) {
                guardOpenEcho();
                DFL.showModal(h(TransferModal, null));
            }
            return { error, id: result?.id ?? undefined };
        });
    }).catch(() => null);
}
// The running copy or move, then how it ended. B or Close leaves it running in
// the background, where the panel's status card still shows it.
function TransferModal({ closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const state = useTransferState();
    const job = state?.transfer;
    if (!job)
        return h(DFL.ModalRoot, { closeModal }, h("div", { style: NOTE }, t("status.loading")));
    const line = transferLine(job);
    const percent = job.running ? job.percent : (job.cancelled || job.failed ? job.percent : 100);
    const title = job.running ? t(`transfer.${job.mode}.title`)
        : job.failed ? t("transfer.failed") : job.cancelled ? t(`transfer.${job.mode}.cancelled`) : t(`transfer.${job.mode}.done`);
    const detail = job.running ? t(line.key, line.values)
        : job.failed ? t("transfer.failed.count", { failed: job.failed, total: job.total })
            : t("transfer.count", { done: job.done, total: job.total });
    return h(DFL.ModalRoot, { closeModal }, h("div", { className: DFL.staticClasses.Title, style: MODAL_TITLE }, title), h("div", { style: { ...NOTE, fontVariantNumeric: "tabular-nums", color: job.failed && !job.running ? ERROR_COLOR : NOTE.color } }, detail), h("div", { style: { height: "8px", borderRadius: "4px", background: "#3d4450", overflow: "hidden", margin: "10px 0" } }, h("div", { style: { height: "100%", width: `${percent}%`, background: "#1a9fff" } })), h("div", { style: { ...NOTE, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, t("transfer.folder", { folder: job.folder })), h(DFL.Focusable, { "flow-children": "row", style: { display: "flex", justifyContent: "flex-end", gap: "8px", marginTop: "16px" } }, job.running ? h(DFL.DialogButton, { style: PLAYER_BUTTON, onClick: () => { cancelTransfer().catch(() => { }); } }, t("transfer.cancel")) : null, h(DFL.DialogButton, { style: PLAYER_BUTTON, onClick: () => closeModal?.() }, job.running ? t("transfer.hide") : t("ok"))));
}
// Watch in HDR, trim, copy, move or delete the recording the player shows: a screen, brackets
// around a play sign, copy as two sheets, move as an arrow into a folder, delete as a bin.
const OPTIONS_WIDTH = 280;
const OPTION_ICONS = {
    watch_hdr: [["rect", { x: 2.5, y: 4, width: 19, height: 13, rx: 2 }], ["path", { d: "M8 20.5h8" }], ["path", { d: "M10.3 7.8v5.4l4.5-2.7z", fill: "currentColor", strokeWidth: 1 }]],
    // Not scissors: over copy and move they are for taking the file out of here.
    trim: [["path", { d: "M7.5 4.5H4v15h3.5M16.5 4.5H20v15h-3.5" }], ["path", { d: "M9.8 8.2v7.6l6-3.8z", fill: "currentColor", stroke: "none" }]],
    copy: [["rect", { x: 8.5, y: 8.5, width: 12.5, height: 12.5, rx: 2 }], ["path", { d: "M15.5 8.5V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v8.5a2 2 0 0 0 2 2h3.5" }]],
    move: [["path", { d: "M3 6.5a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" }], ["path", { d: "M8.5 13.5h7M12.5 10.5l3 3-3 3" }]],
    delete: [["path", { d: "M4 7h16M9.5 7V4.5h5V7M6 7l1 12.2A2 2 0 0 0 9 21h6a2 2 0 0 0 2-1.8L18 7M10 11v6M14 11v6" }]],
};
// Between what is seen or made of the recording and what is done with its file.
const OPTIONS_LINE = { height: "1px", background: "rgba(255, 255, 255, 0.13)", marginBottom: "8px" };
const ICON_LABEL = { display: "flex", alignItems: "center", justifyContent: "center", gap: "9px" };
// What opens it: the menu sign on a badge as high as the HDR one beside it. A unit is a pixel of
// Deck's screen (24 px are 36), which its lines keep to: between two they came out blurred.
function MenuBadge() {
    return h("svg", { viewBox: "0 0 54 36", width: 36, height: 24, style: { display: "block", background: "#3d4450", borderRadius: "4px" } }, ...[9, 16, 23].map((y) => h("rect", { x: 17, y, width: 20, height: 3, rx: 1.5, fill: "#ffffff" })));
}
function OptionsModal({ onChoose, canWatch, canDelete, busy, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const title = SP_REACT.useRef(null);
    SP_REACT.useLayoutEffect(() => narrowDialog(title.current, OPTIONS_WIDTH), []);
    const choose = (action) => {
        closeModal?.();
        onChoose(action);
    };
    const button = (action, disabled = false) => h(DFL.DialogButton, {
        style: { marginBottom: "8px" }, disabled, onClick: () => choose(action),
    }, h("div", { style: ICON_LABEL }, h(LineIcon, { shapes: OPTION_ICONS[action] }), h("span", null, t(action))));
    return h(DFL.ModalRoot, { closeModal }, h("div", { ref: title, className: DFL.staticClasses.Title, style: MODAL_TITLE }, t("options")), h(DFL.Focusable, { "flow-children": "column" }, canWatch ? button("watch_hdr") : null, button("trim", busy), h("div", { style: OPTIONS_LINE }), button("copy", busy), button("move", busy), canDelete ? button("delete") : null), busy ? h("div", { style: NOTE }, t("transfer.busy")) : null);
}
// With state events the job's progress comes twice a second; without them, or
// when they stop, it is asked for this often while the job runs.
const TRANSFER_ASK_MS = 1000;
// The backend's state while a modal is open, for the copy or move job: told by
// events, asked for while a job runs and no event came for a while.
function useTransferState() {
    const [state, setState] = SP_REACT.useState(null);
    const running = SP_REACT.useRef(false);
    SP_REACT.useEffect(() => {
        let alive = true;
        let seq = -1;
        let toldAt = 0;
        const take = (next) => {
            if (!alive || !next || next.seq < seq)
                return;
            seq = next.seq ?? seq;
            running.current = !!next.transfer?.running;
            // Events carry less than an answer; what they leave out is kept.
            setState((last) => ({ ...last, ...next }));
        };
        const ask = () => getState().then(take).catch(() => { });
        ask();
        const stop = listenState((next) => { toldAt = Date.now(); take(next); });
        const timer = setInterval(() => {
            if (running.current && Date.now() - toldAt >= TRANSFER_ASK_MS)
                ask();
        }, TRANSFER_ASK_MS);
        return () => { alive = false; stop(); clearInterval(timer); };
    }, []);
    return state;
}
// Height the player's title, hint/delete row, dialog padding and Steam's bars
// take from the screen, measured on Deck (534 px tall). Only until the player
// has measured what it really has: at 1500x844 it was 235.
const PLAYER_CHROME = 222;
const MARK_STYLE = ".sr-mark.gpfocus > * { outline: 2px solid #ffffff; outline-offset: 3px; }";
const PLAYER_BUTTON = { width: "auto", minWidth: "80px", flex: "0 0 auto" };
// The player's buttons, drawn as Steam draws them, each with what it does.
const PLAYER_KEYS = [
    [["a"], "player.play"], [["left", "right"], "player.seek"], [["l1", "r1"], "player.step"],
    [["y"], "player.fullscreen"], [["b"], "player.back"],
];
function PlayerKeys() {
    return h("div", { style: { display: "flex", alignItems: "center", flexWrap: "wrap", columnGap: "14px", rowGap: "2px" } }, ...PLAYER_KEYS.map(([names, key]) => h("span", { key, style: { display: "inline-flex", alignItems: "center", gap: "4px", whiteSpace: "nowrap" } }, ...names.map((name) => h(ButtonGlyph, { key: name, name, height: 18 })), h("span", null, t(key)))));
}
// What follows the date in the title, smaller where it is too long for the line: a clip made
// with PipeWire, or a recovered one, beside a counter of three digits.
const INFO_SIZE = 16;
const INFO_LEAST_SIZE = 11;
// Plays items[index]; L1 and R1 step to the previous and next recording in the
// album's order (newest first), stopping at either end. onDelete(item, deleted)
// asks first and calls deleted once the file is gone: the player stays open on
// the next recording (indexAfterDelete). onWatch(item, seconds, close) shows it in HDR, in a
// window of its own, and closes the player for that.
function PlayerModal({ items: given, index: startIndex, baseUrl, infos: shared = {}, onDelete, onWatch, closeModal }) {
    SP_REACT.useEffect(markModalShown, []);
    const video = SP_REACT.useRef(null);
    const holder = SP_REACT.useRef(null);
    const slot = SP_REACT.useRef(null);
    const trimBar = SP_REACT.useRef(null);
    const fullSlot = SP_REACT.useRef(null);
    // One video element for both the modal and the full window: it lives in this
    // box, and the box moves between the two. A new element for each place had to
    // load the file again, which showed black frames on every Y.
    const [box, setBox] = SP_REACT.useState(null);
    // The recording whose picture is on screen. After L1/R1 the last one stays on
    // top, paused, until the next one has its first frame, instead of black.
    const [shown, setShown] = SP_REACT.useState(null);
    const [items, setItems] = SP_REACT.useState(given);
    const [index, setIndex] = SP_REACT.useState(startIndex);
    const [failed, setFailed] = SP_REACT.useState(false);
    // Damaged parts skipped in this recording (skipPast), and the last skip.
    const [skipped, setSkipped] = SP_REACT.useState(false);
    const lastSkip = SP_REACT.useRef(null);
    const [full, setFull] = SP_REACT.useState(false);
    // Tallest video box that keeps the dialog between Steam's top and bottom bars.
    const [boxMax, setBoxMax] = SP_REACT.useState(null);
    // Each recording's own size, once its metadata is in (for the full screen).
    const [sizes, setSizes] = SP_REACT.useState({});
    const item = items[index];
    const url = baseUrl + encodeURIComponent(item.name);
    // Size and frame rate after the title: what the list's cards already read, and
    // this one's and its neighbours' fetched ahead, so they come with the title on
    // L1/R1 instead of a moment after it.
    const [infos, setInfos] = SP_REACT.useState(() => ({ ...shared }));
    SP_REACT.useEffect(() => {
        for (const near of [index, index - 1, index + 1]) {
            const name = items[near]?.name;
            if (!name || name in infos)
                continue;
            fetch(`${baseUrl}meta/${encodeURIComponent(name)}`).then((r) => r.json())
                .then((info) => {
                shared[name] = info;
                setInfos((known) => ({ ...known, [name]: info }));
            }).catch(() => { });
        }
    }, [index, items]);
    // The date in the title's size; the method goes with the size and frame rate.
    const [date, ...made] = recordingName(item).split(" · ");
    const step = (by) => {
        const next = index + by;
        if (next < 0 || next >= items.length)
            return;
        setFailed(false);
        setSkipped(false);
        setNotice("");
        lastSkip.current = null;
        video.current?.pause();
        setIndex(next);
    };
    const toggle = () => {
        const element = video.current;
        if (!element)
            return;
        if (element.paused)
            element.play().catch(() => { });
        else
            element.pause();
    };
    const seek = (seconds) => {
        const element = video.current;
        if (!element || !Number.isFinite(element.duration))
            return;
        element.currentTime = Math.min(Math.max(element.currentTime + seconds, 0), element.duration);
    };
    const onDirection = (event) => {
        const button = event?.detail?.button;
        if (button === DFL.GamepadButton.DIR_LEFT)
            seek(-SEEK_SECONDS);
        else if (button === DFL.GamepadButton.DIR_RIGHT)
            seek(SEEK_SECONDS);
        // Full screen: up and down go nowhere, so focus cannot slip to Delete.
        else if (!full)
            return false;
        return true;
    };
    const onButtonDown = (event) => {
        const button = event?.detail?.button;
        if (button === DFL.GamepadButton.BUMPER_LEFT)
            step(-1);
        else if (button === DFL.GamepadButton.BUMPER_RIGHT)
            step(1);
    };
    // Y: the browser's fullscreen needs a real user gesture and refuses Steam's
    // button events, so the player covers the whole Steam window instead.
    const toggleFull = () => setFull((value) => !value);
    const onCancel = (event) => {
        if (!full)
            return false;
        event?.stopPropagation?.();
        toggleFull();
        return true;
    };
    const frameReady = () => setShown(url);
    const onVideoError = (event) => {
        const element = event?.target;
        const skip = element?.error?.code === MEDIA_ERR_DECODE
            ? skipPast(element.currentTime, element.duration, lastSkip.current) : null;
        if (!skip) {
            setFailed(true);
            frameReady();
            return;
        }
        lastSkip.current = skip;
        setSkipped(true);
        element.addEventListener("loadedmetadata", () => {
            element.currentTime = skip.target;
            const { trim } = latest.current;
            // Loaded anew it plays by itself (autoPlay), also where a part is being chosen.
            if (trim && !trim.playing)
                element.pause();
            else
                element.play().catch(() => { });
        }, { once: true });
        element.load();
    };
    const page = holder.current?.ownerDocument;
    const view = page?.defaultView;
    // Full screen draws a video that fits one pixel to one (pixelExactBox);
    // otherwise, and before its size is known, it fills the box.
    const placeVideo = (src) => {
        const size = sizes[src];
        const exact = full && size && view
            ? pixelExactBox(size[0], size[1], view.innerWidth, view.innerHeight, view.devicePixelRatio) : null;
        return exact
            ? { position: "absolute", left: `${exact.left}px`, top: `${exact.top}px`, width: `${exact.width}px`, height: `${exact.height}px`, objectFit: "fill" }
            : { width: "100%", height: "100%", objectFit: "contain" };
    };
    const sizeKnown = (event) => {
        const { videoWidth, videoHeight } = event?.target || {};
        if (videoWidth > 0 && videoHeight > 0)
            setSizes((known) => ({ ...known, [url]: [videoWidth, videoHeight] }));
    };
    const previous = shown && shown !== url ? h("video", {
        key: shown,
        src: shown,
        muted: true,
        playsInline: true,
        style: { position: "absolute", inset: 0, zIndex: 1, background: "#000", ...placeVideo(shown) },
    }) : null;
    const renderVideo = () => [previous, h("video", {
            key: url,
            ref: video,
            src: url,
            autoPlay: true,
            // Not while a part is chosen: its bar is the one under the video.
            controls: !trim,
            // The file is already on the device; Download only copied it to ~/Downloads.
            // Picture-in-picture has no window to float in on game mode, and the
            // fullscreen button is replaced by Y (full window).
            controlsList: "nodownload nofullscreen",
            disablePictureInPicture: true,
            playsInline: true,
            onLoadedMetadata: sizeKnown,
            onLoadedData: frameReady,
            onError: onVideoError,
            onSeeked: seekOn,
            style: { background: "#000", display: "block", ...placeVideo(url) },
        })];
    // Steam's window, not this plugin's context. Known from the second render
    // on, which the box's layout effect brings before anything is painted.
    const screenWidth = page?.defaultView.innerWidth || 16;
    const screenHeight = page?.defaultView.innerHeight || 10;
    const remove = () => {
        if (!onDelete)
            return;
        onDelete(item, () => {
            const left = items.filter((other) => other.name !== item.name);
            const next = indexAfterDelete(index, left.length);
            if (next < 0) {
                closeModal?.();
                return;
            }
            setFailed(false);
            setSkipped(false);
            setNotice("");
            lastSkip.current = null;
            // Nothing of the deleted one kept on top while the next one loads.
            setShown(null);
            setItems(left);
            setIndex(next);
        });
    };
    // An HDR recording can be watched in HDR where the backend says so.
    const isHdr = !!infos[item.name]?.hdr;
    const [usable, setUsable] = SP_REACT.useState(null);
    SP_REACT.useEffect(() => {
        if (isHdr && onWatch)
            viewerUsable().then((can) => setUsable(can === true)).catch(() => setUsable(false));
    }, [isHdr]);
    const canWatch = isHdr && !!usable && !!onWatch;
    const transferState = useTransferState();
    const transfer = transferState?.transfer;
    // The part cut out of it, once it is saved, in the list as it is then.
    const showCut = (name) => listRecordings().then((data) => {
        const found = data?.items?.findIndex((other) => other.name === name) ?? -1;
        if (found < 0)
            return;
        setFailed(false);
        setSkipped(false);
        setNotice("");
        lastSkip.current = null;
        setItems(data.items);
        setIndex(found);
    });
    const { trim, begin, props: trimming, seekOn, press, head, percent } = useTrim(video, holder, transfer, confirmTrim, showCut);
    // As it is now, for what comes later than the drawing it was asked for in.
    const latest = SP_REACT.useRef(null);
    latest.current = { name: item.name, full, trim };
    // HDR is told by the badge under the video, and here only where there is none.
    const infoText = [...made, videoLabel({ ...infos[item.name], hdr: isHdr && (!onWatch || usable === false) })].filter(Boolean).join(" · ");
    const titleLine = SP_REACT.useRef(null);
    const infoPart = SP_REACT.useRef(null);
    SP_REACT.useLayoutEffect(() => {
        const line = titleLine.current, info = infoPart.current;
        if (!line || !info)
            return;
        info.style.fontSize = `${INFO_SIZE}px`;
        info.style.fontSize = `${fittingSize(INFO_SIZE, info.offsetWidth, line.scrollWidth - line.clientWidth, INFO_LEAST_SIZE)}px`;
    }, [date, infoText, index, items.length, boxMax, !trim]);
    const watch = () => {
        const element = video.current;
        element?.pause();
        // From here on, or anew where this had come to its end.
        const { currentTime = 0, duration = 0 } = element ?? {};
        onWatch(item, duration - currentTime > 1 ? currentTime : 0, () => closeModal?.());
    };
    // Copy or move this recording. A move that went through closes the player,
    // as its file has left the save folder; the list behind it follows.
    const [notice, setNotice] = SP_REACT.useState("");
    const [movingJob, setMovingJob] = SP_REACT.useState(null);
    const options = () => {
        if (full)
            return;
        guardOpenEcho();
        DFL.showModal(h(OptionsModal, {
            canWatch,
            canDelete: !!onDelete,
            busy: !!transfer?.running,
            onChoose: (action) => (action === "watch_hdr" ? watch() : action === "trim" ? startTrim() : action === "delete" ? remove() : startTransfer(action)),
        }));
    };
    const startTrim = () => {
        setNotice("");
        begin(item, () => latest.current.name === item.name && !latest.current.full).then((problem) => problem && setNotice(t(problem)));
    };
    const startTransfer = (mode) => {
        setNotice("");
        chooseTransfer([item.name], mode, transferState?.transfer_start || transferState?.output_dir || "").then((started) => {
            if (started?.error)
                setNotice(t(`err.${started.error}`));
            else if (started && mode === "move" && started.id !== undefined)
                setMovingJob(started.id);
        });
    };
    SP_REACT.useEffect(() => {
        if (movingJob === null || !transfer || transfer.id !== movingJob || transfer.running)
            return;
        setMovingJob(null);
        if (transfer.done)
            closeModal?.();
    }, [movingJob, transfer?.id, transfer?.running]);
    // The video box gets what the rest of the dialog leaves between Steam's bars.
    // One pixel spare: offset sizes are whole pixels, and the title line is not
    // (35.33 px with its 20 and 16 px text), so the dialog ran a fraction of a pixel
    // past the scroller, which then moved it on each focus change and touch drag.
    SP_REACT.useLayoutEffect(() => {
        const show = (box) => { if (box > 0)
            setBoxMax(box); };
        const fit = fitPlayerDialog(holder.current, (dialog) => dialog.offsetHeight - slot.current.offsetHeight - (trimBar.current?.offsetHeight ?? 0) + 1, show);
        show(fit?.box ?? 0);
        return fit?.restore;
    }, []);
    SP_REACT.useLayoutEffect(() => {
        const element = holder.current.ownerDocument.createElement("div");
        element.style.width = "100%";
        element.style.height = "100%";
        element.style.position = "relative";
        setBox(element);
    }, []);
    // Moved in one step (appendChild), so the video keeps playing: the browser
    // pauses a media element only when it is still out of the page afterwards.
    SP_REACT.useLayoutEffect(() => {
        const target = full ? fullSlot.current : slot.current;
        if (box && target && box.parentNode !== target)
            target.appendChild(box);
    }, [box, full, page]);
    // Stop loading when the modal goes away. A layout cleanup runs before React
    // takes the videos out of the box (and clears the video ref); a plain
    // effect's cleanup would find neither.
    SP_REACT.useLayoutEffect(() => () => {
        box?.querySelectorAll("video").forEach((element) => {
            element.pause();
            element.removeAttribute("src");
            element.load();
        });
    }, [box]);
    // A picture that is pressed itself, as Steam's badge: no button around it, but room for a
    // finger, beyond the row's ends too, and what is above and below it.
    const mark = (label, press, picture) => h(DFL.Focusable, {
        className: `sr-mark sr-mark-${label}`, role: "button", "aria-label": t(label), noFocusRing: true,
        style: { padding: "8px", margin: "-8px", cursor: "pointer" },
        onActivate: press, onClick: press, onOKActionDescription: t(label),
        // L1 and R1 step from here too, as from the video.
        onButtonDown,
    }, picture);
    return h(DFL.ModalRoot, { closeModal }, 
    // One line on Deck's screen: Steam's Title class is 22 px, and at that size the
    // date, method, size, frame rate and counter (606 px) did not fit its 573 px.
    // Longer ones get smaller, and end in an ellipsis where that is not enough. No line
    // height of their own: smaller, they made the line higher and the video less so.
    h("div", { className: DFL.staticClasses.Title, style: { ...MODAL_TITLE, paddingTop: 0, marginBottom: "6px", display: "flex", alignItems: "center", gap: "12px", fontSize: "20px" } }, h("span", { ref: titleLine, style: { flex: "1 1 auto", minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, trim ? t("trim") : date, trim ? h("span", { style: { color: "#8b929a", fontSize: `${INFO_SIZE}px`, lineHeight: 0, ...(trim.error ? { color: ERROR_COLOR } : null) } }, ` · ${trim.error ? t(trim.error) : date}`)
        : infoText ? h("span", { ref: infoPart, style: { color: "#8b929a", fontSize: `${INFO_SIZE}px`, lineHeight: 0 } }, ` · ${infoText}`) : null), h("span", { style: { color: "#8b929a", flex: "0 0 auto", fontVariantNumeric: "tabular-nums" } }, trim ? trimLength(trim) : `${index + 1} / ${items.length}`)), h(DFL.Focusable, trim ? { ...trimming, noFocusRing: true } : {
        onActivate: toggle,
        onGamepadDirection: onDirection,
        onButtonDown,
        onOptionsButton: toggleFull,
        onMenuButton: options,
        onMenuActionDescription: full ? undefined : t("options"),
        onOptionsActionDescription: t("player.fullscreen"),
        onSecondaryButton: full ? undefined : remove,
        onSecondaryActionDescription: onDelete && !full ? t("delete") : undefined,
        onCancelButton: onCancel,
        noFocusRing: false,
    }, h("div", { ref: holder }, 
    // The video box takes what the title and the hint/delete row leave
    // between Steam's bars (boxMax, fitPlayerDialog). Sized by the screen's shape, which recordings share, and not by the
    // video: a new video has no size until its metadata loads, and sizing
    // by it made the modal shrink and grow back on L1/R1.
    h("div", { ref: slot, style: {
            width: "100%",
            aspectRatio: `${screenWidth} / ${screenHeight}`,
            maxHeight: `calc(${boxMax ? `${boxMax}px` : `100vh - ${PLAYER_CHROME}px`} - ${trim ? TRIM_BAR_HEIGHT : 0}px)`,
            background: "#000",
        } }))), box ? SP_REACTDOM.createPortal(renderVideo(), box) : null, 
    // Kept in the page and only hidden, so the box never leaves the document.
    page ? SP_REACTDOM.createPortal(h("div", {
        ref: fullSlot,
        style: { position: "fixed", inset: 0, zIndex: 10000, background: "#000", display: full ? "block" : "none" },
    }), page.body) : null, trim ? h("div", { ref: trimBar }, h(TrimBar, { trim, put: press.put, head })) : null, h("div", { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", minHeight: "24px", marginTop: "8px" } }, trim ? h("div", { style: NOTE }, h(TrimKeys, { trim, press, percent })) : h("div", { style: notice ? { ...NOTE, color: ERROR_COLOR } : NOTE }, notice || (failed || skipped ? t(failed ? "player.error" : "player.skipped") : h(PlayerKeys))), 
    // Hidden but kept while full: removing it shortened the modal, which
    // moved the video up and down while Steam's focus ring stayed where it
    // was. Up and down are blocked while full, so focus cannot reach it.
    // While a part is chosen its keys take that room: in Korean they filled all but
    // 6 px of what an HDR recording's two marks left (2026-12-31).
    h(DFL.Focusable, { "flow-children": "row", style: { display: trim ? "none" : "flex", alignItems: "center", gap: "16px", flex: "0 0 auto", visibility: full ? "hidden" : "visible" } }, h("style", null, MARK_STYLE), canWatch ? mark("watch_hdr", watch, h(HdrBadge)) : null, 
    // The sign alone: with "Options" beside it, the hint wrapped onto a second
    // line in English.
    mark("options", options, h(MenuBadge)))));
}

// Layer 5: an HDR recording in HDR, in a window of its own (viewer.py), which Steam runs
// as it does a game: for a shortcut, which is made once and stays, hidden.
const NAME = "Screen Recorder";
// The shortcuts there may be in the library: the one used each time, as Steam keeps a little
// of every one there ever was, and any that are to go: those it cannot hide, a second one.
const KEPT = "screen-recorder.viewer";
const STILL_RUNS_MS = 3000;
const TRIES = 5;
let watching = false;
let current = 0; // the shortcut of the one being watched
// What its bar calls the buttons.
const words = () => ({
    play: t("viewer.play"), pause: t("viewer.pause"), seek: t("player.seek"),
    previous: t("viewer.previous"), next: t("viewer.next"), close: t("viewer.close"),
});
function keptShortcuts() {
    try {
        return [].concat(JSON.parse(localStorage.getItem(KEPT) || "[]"));
    }
    catch {
        return [];
    }
}
function keepShortcuts(apps) {
    if (apps.length)
        localStorage.setItem(KEPT, JSON.stringify(apps));
    else
        localStorage.removeItem(KEPT);
}
// Takes out of the library all but the one being watched, or else a hidden one for the next,
// and those that are not to be yet (removeShortcut) after a while: Steam may take one for
// running a moment longer. loading: as the plugin loads, when Steam may not know yet what is
// hidden, so that the others go at the last try.
function tidyViewers(loading = false, tries = TRIES) {
    let left = keptShortcuts();
    let stays = current;
    try {
        stays ||= left.find((app) => hasShortcut(app, NAME) && shortcutHidden(app)) ?? 0;
        left = left.filter((app) => app === stays || loading && tries > 1 || !removeShortcut(app, NAME));
        keepShortcuts(left);
    }
    catch {
        // As those that are not to be yet: this is also called as the plugin loads.
    }
    if (tries > 1 && left.some((app) => app !== stays))
        setTimeout(() => tidyViewers(loading, tries - 1), STILL_RUNS_MS);
}
// As the plugin goes, for good or for another version: none is left behind.
function removeViewers() {
    try {
        keepShortcuts(keptShortcuts().filter((app) => !removeShortcut(app, NAME)));
    }
    catch {
        // Left for the next load.
    }
}
async function viewerShortcut() {
    const kept = keptShortcuts().find((app) => hasShortcut(app, NAME));
    for (const until = Date.now() + STILL_RUNS_MS; kept && shortcutRuns(kept) && Date.now() < until;)
        await new Promise((done) => setTimeout(done, 50));
    const app = kept && !shortcutRuns(kept) ? kept : await addShortcut(NAME);
    current = app;
    keepShortcuts([app, ...keptShortcuts().filter((left) => left !== app)]);
    hideShortcut(app);
    return app;
}
// Shows the recording from at seconds on. close: Steam's own windows, which would be over
// it. Resolves as it is closed, with the recording shown last and why none was, or ""; or
// with null when it has not come to that, and nothing was closed.
async function watchInHdr(name, at, close) {
    if (watching)
        return null;
    watching = true;
    let closed = false;
    let ended = { name, error: "" };
    try {
        const app = await viewerShortcut();
        const command = await startViewer(name, at, app, words());
        if (!command)
            throw new Error("not possible here");
        await runShortcut(app, NAME, command.exe, command.options, () => {
            closed = true;
            close();
        });
        const told = await viewerEnded();
        ended = { name: told?.name || name, error: told?.error ?? "" };
    }
    catch (error) {
        ended.error = String(error);
    }
    watching = false;
    current = 0;
    tidyViewers();
    if (ended.error)
        toaster?.toast?.({ title: t("watch_hdr"), body: t("watch_hdr.failed") });
    return closed ? ended : null;
}

// Layer 6: the recordings list, and the ways into the player.

function openRecordings() {
    listRecordings().then((data) => {
        guardOpenEcho();
        DFL.showModal(h(RecordingsModal, { data }));
    }).catch(() => { });
}
// Shows a recording in HDR, in a window of its own, then the list again on the one shown
// last there, or the player over it where that did not work.
function watch(item, at, close) {
    watchInHdr(item.name, at, close).then((ended) => ended && listRecordings().then((data) => {
        guardOpenEcho();
        DFL.showModal(h(RecordingsModal, { data, at: ended.name, playing: !!ended.error }));
    })).catch(() => { });
}
// The player straight away, with the whole list for L1/R1. A recording that is
// no longer in the save folder (deleted, or the folder changed) opens the list.
let lastOpenAt = 0;
const LAST_OPEN_DEDUPE_MS = 500;
function openLastRecording(path) {
    const at = Date.now();
    if (at - lastOpenAt < LAST_OPEN_DEDUPE_MS || at - menuReturnedAt < MENU_ECHO_MS)
        return;
    lastOpenAt = at;
    // Focus comes back to this row when the panel is rebuilt after the modal.
    markMenuOpen("last");
    listRecordings().then((data) => {
        const items = data?.items ?? [];
        const index = items.findIndex((item) => item.name === basename(path));
        guardOpenEcho();
        if (index < 0) {
            DFL.showModal(h(RecordingsModal, { data }));
            return;
        }
        DFL.showModal(h(PlayerModal, {
            items, baseUrl: data.base_url ?? "", index,
            onDelete: (item, deleted) => confirmDelete(item, () => deleted()),
            onWatch: watch,
        }));
    }).catch(() => { });
}
// How often, and for how long, the card to begin on is looked for.
const BEGIN_LOOK_MS = 50;
const BEGIN_LIMIT_MS = 3000;
const ALBUM_CSS = `
.sr-card { box-sizing: border-box; border-radius: 6px; padding: 4px; outline: 2px solid transparent; }
.sr-card.gpfocus { outline-color: #ffffff; background: rgba(255, 255, 255, 0.08); }
.sr-card.sr-selected { outline-color: #1a9fff; background: rgba(26, 159, 255, 0.16); }
.sr-card.sr-selected.gpfocus { outline-color: #ffffff; }
.sr-thumb { position: relative; aspect-ratio: 16 / 10; background: #23262e; border-radius: 4px; overflow: hidden; }
.sr-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.sr-duration { position: absolute; right: 4px; bottom: 4px; padding: 0 4px; border-radius: 3px;
  background: rgba(0, 0, 0, 0.75); color: #fff; font-size: 11px; line-height: 16px; }
.sr-check { position: absolute; left: 4px; top: 4px; width: 20px; height: 20px; box-sizing: border-box;
  border-radius: 50%; border: 2px solid #fff; background: rgba(0, 0, 0, 0.45);
  color: #fff; font-size: 13px; line-height: 16px; text-align: center; font-weight: bold; }
.sr-card.sr-selected .sr-check { background: #1a9fff; border-color: #1a9fff; }
.sr-recovering { display: flex; align-items: center; justify-content: center; color: #8b929a; font-size: 13px; }
.sr-caption { font-size: 12px; line-height: 16px; margin-top: 4px; color: #dcdedf; }
.sr-caption span { color: #8b929a; }
.sr-head { display: flex; align-items: center; gap: 12px; height: 40px; margin-bottom: 12px; }
.sr-actions { flex: 1 1 auto; min-width: 0; display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.sr-fit { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sr-bar { height: 6px; border-radius: 3px; background: #3d4450; overflow: hidden; margin-top: 4px; }
.sr-bar div { height: 100%; background: #1a9fff; }
`;
// The title line keeps one height whether it holds the selection's buttons, a
// running copy or move, or the hint: the cards below never move, and Steam's
// focus box stays on the card it was on.
const PAGE_COUNT = { ...MODAL_TITLE, marginBottom: 0, display: "flex", alignItems: "center", gap: "10px", flex: "0 0 auto",
    fontSize: "20px", color: "#8b929a", fontVariantNumeric: "tabular-nums", whiteSpace: "nowrap" };
const ACTION_BUTTON = { width: "auto", minWidth: "72px", flex: "0 0 auto", height: "36px", minHeight: 0, padding: "0 14px" };
function AlbumCard({ item, baseUrl, columns, infos, selecting, selected, onOpen, onDelete, onSelect, onCancel, onButtonDown }) {
    const [info, setInfo] = SP_REACT.useState(infos[item.name] ?? null);
    const duration = info?.duration;
    const name = encodeURIComponent(item.name);
    // The thumbnail request makes the frame and the length, size and frame rate; then
    // read them. The card shows the length; the size and frame rate are kept for the
    // player, which shows them with the title.
    const onLoad = () => fetch(`${baseUrl}meta/${name}`).then((r) => r.json())
        .then((known) => { infos[item.name] = known; setInfo(known); }).catch(() => { });
    const [date, ...made] = recordingName(item).split(" · ");
    return h(DFL.Focusable, {
        className: selected ? "sr-card sr-selected" : "sr-card",
        "data-name": item.name,
        // The cards and the gaps between them fill the row exactly, so it stays
        // centered; a last row that is short keeps the same card size.
        style: { flex: `0 0 calc((100% - ${(columns - 1) * ALBUM_GAP}px) / ${columns})` },
        // The menu button starts and ends a selection. While selecting, A picks the
        // card and B leaves the selection, not the list.
        onActivate: selecting ? onSelect : onOpen,
        onOKActionDescription: selecting ? t("select") : t("play"),
        onSecondaryButton: selecting ? undefined : onDelete,
        onSecondaryActionDescription: selecting ? undefined : t("delete"),
        onMenuButton: selecting ? onCancel : onSelect,
        onMenuActionDescription: t("options"),
        onCancelButton: onCancel,
        onButtonDown,
    }, h("div", { className: "sr-thumb" }, h("img", { src: `${baseUrl}thumb/${name}`, loading: "lazy", onLoad }), selecting ? h("div", { className: "sr-check" }, selected ? "✓" : "") : null, duration ? h("div", { className: "sr-duration" }, durationLabel(duration)) : null), h("div", { className: "sr-caption" }, date || item.name, h("br"), h("span", null, [...made, sizeLabel(item.size)].join(" · "))));
}
// A capture left on a drive that was pulled out (the backend's leftover_captures):
// shown first, being saved, waiting for the recording now to end, or failed.
// Nothing to play or pick; only a failed one can be deleted, with X.
function RecoveringCard({ item, columns, onCancel, onButtonDown, onDelete }) {
    const [date] = recordingName(item).split(" · ");
    const failed = item.status === "failed";
    const label = t(failed ? "recovering.failed" : item.status === "waiting" ? "recovering.waiting" : "recovering");
    return h(DFL.Focusable, {
        className: "sr-card",
        style: { flex: `0 0 calc((100% - ${(columns - 1) * ALBUM_GAP}px) / ${columns})` },
        onActivate: () => { },
        onSecondaryButton: failed ? onDelete : undefined,
        onSecondaryActionDescription: failed ? t("delete") : undefined,
        onCancelButton: onCancel,
        onButtonDown,
    }, h("div", { className: "sr-thumb sr-recovering", style: failed ? { color: ERROR_COLOR } : undefined }, label), h("div", { className: "sr-caption" }, date || item.name, h("br"), h("span", null, label)));
}
// at: the recording to begin on, and playing, to play at once.
function RecordingsModal({ data, at, playing, closeModal }) {
    const [items, setItems] = SP_REACT.useState(data?.items ?? []);
    const [recovering, setRecovering] = SP_REACT.useState(data?.recovering ?? []);
    const baseUrl = data?.base_url ?? "";
    // Each recording's meta by name, filled by the cards and the player.
    const infos = SP_REACT.useRef({}).current;
    // The menu button starts a selection of recordings to copy or move; B or the
    // menu button again ends it.
    const [selecting, setSelecting] = SP_REACT.useState(false);
    const [selected, setSelected] = SP_REACT.useState(() => new Set());
    // Why the last copy or move did not start.
    const [notice, setNotice] = SP_REACT.useState("");
    const state = useTransferState();
    const transfer = state?.transfer;
    const line = transferLine(transfer);
    // From a card, or from the player, which goes on to the next one (deleted).
    const remove = (item, deleted) => confirmDelete(item, (left) => {
        setItems(left ?? items.filter((i) => i.name !== item.name));
        deleted?.();
    });
    const play = (item) => {
        guardOpenEcho();
        DFL.showModal(h(PlayerModal, { items, baseUrl, infos, index: items.indexOf(item), onDelete: remove,
            onWatch: (shown, seconds, close) => watch(shown, seconds, () => { close(); closeModal?.(); }) }));
    };
    const endSelection = () => {
        setSelecting(false);
        setSelected(new Set());
    };
    const select = (item) => {
        setSelecting(true);
        setNotice("");
        setSelected((last) => toggleSelected(last, item.name));
    };
    const onCancel = (event) => {
        if (!selecting)
            return false;
        event?.stopPropagation?.();
        endSelection();
        return true;
    };
    const names = selectedNames(items, selected);
    const start = (mode) => {
        setNotice("");
        chooseTransfer(names, mode, state?.transfer_start || state?.output_dir || "").then((started) => {
            if (started?.error)
                setNotice(t(`err.${started.error}`));
            else if (started)
                endSelection();
        });
    };
    // Deletes the selection after asking, one by one, then reads the list again.
    const removeSelected = () => {
        const doomed = names;
        guardOpenEcho();
        DFL.showModal(h(GuardedConfirmModal, {
            strTitle: t("delete.many.title", { count: doomed.length }),
            strDescription: t("delete.many.body"),
            strOKButtonText: t("delete"),
            onOK: () => doomed.reduce((done, name) => done.then(() => deleteRecording(name).catch(() => null)), Promise.resolve())
                .then(() => listRecordings())
                .then((next) => {
                if (next?.items)
                    setItems(next.items);
                endSelection();
            })
                .catch(() => { }),
        }));
    };
    // A page at a time, in whole rows; the player still gets every recording.
    const [columns, setColumns] = SP_REACT.useState(ALBUM_COLUMNS);
    const size = pageSize(columns);
    const [page, setPage] = SP_REACT.useState(0);
    const pages = pageCount(items.length, size);
    const current = clampPage(page, items.length, size);
    const shown = items.slice(current * size, (current + 1) * size);
    // Steam keeps focus and the scroll where they were on the new page.
    const turnPage = (by) => setPage(clampPage(current + by, items.length, size));
    const onButtonDown = (event) => {
        const button = event?.detail?.button;
        if (button === DFL.GamepadButton.BUMPER_LEFT)
            turnPage(-1);
        else if (button === DFL.GamepadButton.BUMPER_RIGHT)
            turnPage(1);
    };
    // A capture that could not be recovered goes after asking.
    const removeLeftover = (item) => {
        guardOpenEcho();
        DFL.showModal(h(GuardedConfirmModal, {
            strTitle: t("recovering.delete.title"),
            strDescription: t("recovering.delete.body"),
            strOKButtonText: t("delete"),
            onOK: () => deleteLeftover(item.folder).then((next) => {
                if (next?.items)
                    setItems(next.items);
                if (next?.recovering)
                    setRecovering(next.recovering);
            }).catch(() => { }),
        }));
    };
    // Read again when a save ends (finished counts it, status leaves "saving")
    // while captures are being recovered: each comes in as its recording.
    SP_REACT.useEffect(() => {
        if (!recovering.length || !state || state.status === "saving")
            return;
        listRecordings().then((next) => {
            if (!next?.items)
                return;
            setItems(next.items);
            setRecovering(next.recovering ?? []);
        }).catch(() => { });
    }, [state?.status, state?.finished]);
    // A move takes recordings out of the save folder, a cut adds one: the list follows each.
    const moved = ["move", "trim"].includes(transfer?.mode) ? `${transfer.id}:${transfer.done}:${transfer.running}` : "";
    SP_REACT.useEffect(() => {
        if (!moved)
            return;
        listRecordings().then((next) => {
            const left = next?.items;
            if (!left)
                return;
            setItems(left);
            setSelected((last) => new Set(selectedNames(left, last)));
        }).catch(() => { });
    }, [moved]);
    SP_REACT.useEffect(markModalShown, []);
    const title = SP_REACT.useRef(null);
    const first = at ? items.findIndex((item) => item.name === at) : -1;
    // As wide as the player, then as many columns as fit cards of Deck's size.
    SP_REACT.useLayoutEffect(() => {
        const count = () => setColumns(albumColumns(title.current.offsetWidth));
        const fit = fitPlayerDialog(title.current, undefined, count);
        count();
        if (first >= 0)
            setPage(Math.floor(first / pageSize(albumColumns(title.current.offsetWidth))));
        return fit?.restore;
    }, []);
    // Focus on it once its card is there, after Steam's own on the first one.
    SP_REACT.useEffect(() => {
        if (first < 0)
            return;
        const until = Date.now() + BEGIN_LIMIT_MS;
        const timer = setInterval(() => {
            const card = title.current?.parentNode?.querySelector(`[data-name="${at}"]`);
            if (!card && Date.now() < until)
                return;
            clearInterval(timer);
            takeSteamFocus(card);
            if (playing)
                play(items[first]);
        }, BEGIN_LOOK_MS);
        return () => clearInterval(timer);
    }, []);
    // Rows of cards, so up/down and left/right move like a grid. Up or down, into the
    // card nearest across: Steam otherwise went to the row's first or last focused one.
    const across = { navEntryPreferPosition: DFL.NavEntryPositionPreferences.MAINTAIN_X };
    const rows = [];
    const cards = current === 0 ? [...recovering.map((item) => ({ ...item, recovering: true })), ...shown] : shown;
    for (let i = 0; i < cards.length; i += columns)
        rows.push(cards.slice(i, i + columns));
    const button = (label, onClick, disabled = false) => h(DFL.DialogButton, { style: ACTION_BUTTON, onClick, disabled, onCancelButton: onCancel }, label);
    return h(DFL.ModalRoot, { closeModal }, h("style", null, ALBUM_CSS), h("div", { ref: title, className: "sr-head" }, h("div", { className: DFL.staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: 0, flex: "0 0 auto" } }, t("recordings")), selecting ? h(DFL.Focusable, { className: "sr-actions", "flow-children": "row", onCancelButton: onCancel }, h("div", { className: "sr-fit", style: NOTE }, t("select.count", { count: names.length })), button(t("copy"), () => start("copy"), !names.length || !!line), button(t("move"), () => start("move"), !names.length || !!line), button(t("delete"), removeSelected, !names.length || !!line), 
    // This page: all of it, or, when it all is, none of it.
    button(t(shown.length && shown.every((item) => selected.has(item.name)) ? "select.none" : "select.all"), () => setSelected((last) => togglePage(last, shown.map((item) => item.name)))))
        : items.length ? h("div", { className: "sr-actions" }, line ? h("div", { style: { flex: "0 1 260px", minWidth: 0 } }, h("div", { className: "sr-fit", style: { ...NOTE, fontVariantNumeric: "tabular-nums" } }, t(line.key, line.values)), h("div", { className: "sr-bar" }, h("div", { style: { width: `${line.values.percent}%` } })))
            // L1 and R1 on either side of the page, which reads like the player's count.
            : pages > 1 ? h("div", { className: DFL.staticClasses.Title, style: PAGE_COUNT }, h(ButtonGlyph, { name: "l1" }), `${current + 1} / ${pages}`, h(ButtonGlyph, { name: "r1" })) : null) : null), 
    // Steam's footer already shows A, X, the menu button and B; only an empty
    // folder needs a line.
    items.length || recovering.length ? null : h("div", { style: { ...NOTE, marginBottom: "10px" } }, t("recordings.empty")), notice ? h("div", { style: { ...NOTE, color: ERROR_COLOR, marginBottom: "10px" } }, notice) : null, ...rows.map((row) => h(DFL.Focusable, {
        key: row[0].name,
        "flow-children": "row",
        ...across,
        style: { display: "flex", gap: `${ALBUM_GAP}px`, marginBottom: `${ALBUM_GAP}px` },
    }, ...row.map((item) => item.recovering ? h(RecoveringCard, { key: item.name, item, columns, onCancel, onButtonDown, onDelete: () => removeLeftover(item) }) : h(AlbumCard, {
        key: item.name, item, baseUrl, columns, infos, selecting,
        selected: selected.has(item.name),
        onOpen: () => play(item),
        onDelete: () => remove(item),
        onSelect: () => select(item),
        onCancel,
        onButtonDown,
    })))), pages > 1 ? h(DFL.Focusable, {
        "flow-children": "row",
        ...across,
        style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "12px" },
        onCancelButton: onCancel,
        onButtonDown,
    }, h(DFL.DialogButton, { style: ACTION_BUTTON, disabled: current === 0, onClick: () => turnPage(-1) }, t("page.prev")), h("div", { style: { ...NOTE, fontVariantNumeric: "tabular-nums" } }, t("page.count", { page: current + 1, pages })), h(DFL.DialogButton, { style: ACTION_BUTTON, disabled: current === pages - 1, onClick: () => turnPage(1) }, t("page.next"))) : null);
}

// Layer 6: the instant replay in the panel: the button beside the record card that saves
// it, the marks of its lengths, where it is kept, and what main.py says of that (replay_view).

const REPLAY_STORES = ["memory", "auto", "ssd"];
// How each place suits what is to be kept, in main.py's words (replay_places).
const SUIT_COLORS = { good: "#5fd38a", caution: WARN_COLOR, bad: ERROR_COLOR, possible: "#8b929a" };
// Steam's slider with three notches, each stretch of its track in the color of the
// notch it is around, 4 px apart. Its own class names change, but for the few it gives
// themes; the notches are found by where they are.
const NOTCHES = '.sr-replay-store [role="slider"] > .SliderControl + *';
const notchStyle = (at) => `${NOTCHES} > :nth-child(${at + 1}) > :last-child { color: var(--sr-suit-${at}); }
${NOTCHES} > :nth-child(${at + 1}) > :first-child { background: var(--sr-suit-${at}) !important; }`;
const STORE_STYLE = `.sr-replay-store [role="slider"] .SliderTrack { background: linear-gradient(90deg, var(--sr-suit-0) 0 calc(25% - 2px), transparent 0 calc(25% + 2px), var(--sr-suit-1) 0 calc(75% - 2px), transparent 0 calc(75% + 2px), var(--sr-suit-2) 0) !important; }
.sr-replay-store [role="slider"] .SliderTrack::before { display: none !important; }
.sr-replay-store [role="slider"] .SliderHandle { background: var(--sr-suit) !important; box-shadow: inset 0 0 0 5px #fff, 0 0 5px rgba(0, 0, 0, 0.35) !important; }
${NOTCHES} > * > :last-child { font-size: 12px; line-height: 14px; white-space: nowrap; letter-spacing: 0; text-transform: none; }
${NOTCHES} > :first-child > :last-child { transform: translateX(5px); }
${REPLAY_STORES.map((_, at) => notchStyle(at)).join("\n")}`;
// Under the length's slider, where its handle is for the shortest and each 5 minutes: the
// lengths are closer together up to 5 minutes, which Steam's own notches cannot be.
const HANDLE_IN = 12; // the middle of the handle from the track's end, at either end
function LengthMarks({ seconds, kept }) {
    const marks = seconds.filter((length, at) => !at || length % 300 === 0);
    return h("div", { className: "sr-length-marks", style: { position: "relative", height: "19px", fontSize: "11px", lineHeight: "13px", color: "#b8bcbf" } }, ...marks.map((length) => h("div", {
        key: length,
        style: {
            position: "absolute", top: 0, transform: "translateX(-50%)", whiteSpace: "nowrap",
            left: `calc(${HANDLE_IN}px + (100% - ${2 * HANDLE_IN}px) * ${(seconds.indexOf(length) / (seconds.length - 1)).toFixed(4)})`,
            display: "flex", flexDirection: "column", alignItems: "center", gap: "2px",
            ...(length === kept ? { color: "#fff" } : {}),
        },
    }, h("div", { style: { width: "2px", height: "4px", background: length === kept ? "#1a9fff" : "#8b929a" } }), h("span", null, replayLength(length)))));
}
function StoreSlider({ suits, store, onChange }) {
    const colors = REPLAY_STORES.map((name) => SUIT_COLORS[suits[name]]);
    const at = Math.max(REPLAY_STORES.indexOf(store), 0);
    return h("div", { className: "sr-replay-store", style: { ...Object.fromEntries(colors.map((color, i) => [`--sr-suit-${i}`, color])), "--sr-suit": colors[at] } }, h("style", null, STORE_STYLE), h(DFL.SliderField, {
        label: t("replay.store"),
        bottomSeparator: "none",
        value: at,
        min: 0,
        max: REPLAY_STORES.length - 1,
        step: 1,
        notchCount: REPLAY_STORES.length,
        notchTicksVisible: true,
        notchLabels: REPLAY_STORES.map((name, i) => ({ notchIndex: i, label: t(`replay.store.${name}`), value: i })),
        onChange: (value) => onChange(REPLAY_STORES[value]),
    }));
}
// What the choice comes to: how it suits, in its color, and why.
function storeAdvice(replay, store) {
    const { suits, auto_place: place } = replay;
    // Too little free to save one from memory (StoreNote says so): not said of the SSD as well.
    const full = suits.ssd === "bad" && !replay.clip_room;
    const why = {
        memory: () => t(`replay.memory.${suits.memory}`, { length: replayLength(replay.memory_seconds) }),
        ssd: () => t(`replay.ssd.${suits.ssd}`, aboutSize(suits.ssd === "bad" ? replay.ssd_room : replay.ssd_hour)),
    };
    const color = SUIT_COLORS[suits[store]];
    if (store !== "auto")
        return { color, head: t(`replay.${suits[store]}`), why: [why[store]()] };
    // All of it fits nowhere: why not, for both.
    if (suits.auto === "bad")
        return { color, head: t("replay.auto.bad"), why: [why.memory(), ...(full ? [why.ssd()] : [])] };
    return {
        color,
        head: t("replay.auto", { word: t(`replay.${suits.auto}`), store: t(`replay.auto.${place}`) }),
        // On the SSD though memory would hold it, as little of that is free: not that memory would do.
        why: suits.auto === "good" ? (place === "ssd" ? [t("replay.ssd.good", aboutSize(replay.ssd_hour))] : []) : [why.memory(), ...(full ? [why.ssd()] : [])],
    };
}
function StoreNote({ replay, prefs, recording = false }) {
    const { color, head, why } = storeAdvice(replay, prefs.replay_store);
    const [width, height] = replay.size;
    return h("div", { style: NOTE }, h("div", null, t("replay.size", { ...aboutSize(replay.bytes), width, height, length: replayLength(prefs.replay_seconds) })), h("div", { style: { color, fontWeight: "bold" } }, head), ...why.map((line) => h("div", { key: line }, line)), 
    // Kept on the SSD, it would not start with so little: that is said already.
    replay.clip_room && prefs.replay_store !== "ssd" ? h("div", { key: "room", style: { color: WARN_COLOR } }, t("replay.room", aboutSize(replay.clip_room))) : null, replay.fat32 ? h("div", { key: "fat32", style: { color: WARN_COLOR } }, t("replay.fat32")) : null, ["on", "starting"].includes(replay.state) ? h("div", { key: "anew" }, t(recording ? "replay.anew.later" : "replay.anew")) : null);
}
// The button beside the record card, as tall as the card and folding with it, to its
// icon alone (the panel's --sr-card-fold). It has the card's edge in focus too. Faint
// while a press does nothing: before anything is kept, and while a clip is saved. It
// says no length: less than the one chosen is kept just after a clip or a start.
function ReplaySaveButton({ ready, saving, onPress }) {
    const press = () => { if (ready && !saving)
        onPress(); };
    return h(DFL.Focusable, {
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
    }, h("div", { style: { display: "flex", opacity: ready && !saving ? 1 : 0.4 } }, h(LineIcon, { shapes: REPLAY_ICON, size: 24 })), h("div", { style: {
            fontSize: "12px", lineHeight: "16px", fontWeight: "bold", whiteSpace: "nowrap", overflow: "hidden",
            height: "calc(16px * (1 - var(--sr-card-fold, 0)))", marginTop: "calc(3px * (1 - var(--sr-card-fold, 0)))", opacity: "calc(1 - var(--sr-card-fold, 0))",
        } }, saving ? t("replay.saving") : t("replay.save")));
}

// Layer 6: choosing a shortcut, the recording's or the replay's: two buttons, called as
// Steam Deck's are on every controller.

const shortcutLabel = (buttons) => buttons.map(buttonLabel).join(" + ");
const shortcutGlyphs = (buttons) => h("span", { style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "8px" } }, h(ButtonGlyph, { key: buttons[0], name: buttons[0] }), "+", h(ButtonGlyph, { key: buttons[1], name: buttons[1] }));
// What Steam does with STEAM and each button, where it is left as it comes.
const STEAM_USES = {
    a: "record", b: "quit", x: "keyboard", y: "marker", r1: "screenshot", l1: "magnifier", view: "reader",
    l2: "click", r2: "click", up: "clip", down: "key", left: "key", right: "key",
};
function steamUse(buttons) {
    return buttons.includes("steam") ? STEAM_USES[buttons.find((name) => name !== "steam") ?? ""] ?? "" : "";
}
// Most other controllers have none of these.
const DECK_ONLY = ["qam", "l4", "r4", "l5", "r5"];
// What to know of the shortcut on a controller that is not the handheld's own.
function otherControllers(buttons) {
    const missing = buttons.filter((name) => DECK_ONLY.includes(name)).map((name) => `{${name}}`);
    return missing.length ? t("shortcut.other.missing", { buttons: missing.join("·") })
        : buttons.includes("steam") ? t("shortcut.other.steam") : "";
}
// Two lists of pictures, and a button that keeps its width as its text changes.
const MODAL_WIDTH = 470;
const PRESS_BUTTON = { width: "112px", minWidth: 0, padding: "10px 0", whiteSpace: "nowrap" };
const RESET_BUTTON = { flex: "0 0 40px", minWidth: 0, padding: "10px 0", display: "flex", justifyContent: "center" };
const ROW = { display: "flex", gap: "8px" };
// After the buttons are let go the page still hears of it for a moment.
const RELEASE_ECHO_MS = 300;
// What each shortcut's popup is called, what stores it, and what its buttons being the
// other shortcut's is told as: main.py keeps the two apart.
const KINDS = {
    record: { title: "shortcut.title", store: setShortcutButtons, same: "shortcut.same.replay" },
    replay: { title: "replay.shortcut.title", store: setReplayShortcutButtons, same: "shortcut.same" },
};
// taken: the other shortcut's buttons.
function ShortcutModal({ kind = "record", buttons, chosen, taken = [], onSaved, closeModal }) {
    const { title, store, same } = KINDS[kind];
    SP_REACT.useEffect(markModalShown, []);
    const [pair, setPair] = SP_REACT.useState(chosen);
    const [pressing, setPressing] = SP_REACT.useState(false);
    const [pressed, setPressed] = SP_REACT.useState([]);
    const [notice, setNotice] = SP_REACT.useState("");
    const element = SP_REACT.useRef(null);
    const pressButton = SP_REACT.useRef(null);
    const gone = SP_REACT.useRef(false);
    const canceled = SP_REACT.useRef(false);
    SP_REACT.useLayoutEffect(() => narrowDialog(element.current, MODAL_WIDTH), []);
    SP_REACT.useEffect(() => () => {
        gone.current = true;
        cancelShortcutCapture().catch(() => { });
    }, []);
    SP_REACT.useEffect(() => listenState((state) => setPressed(state.shortcut_pressed ?? [])), []);
    const press = () => {
        // By touch or a mouse: a controller's buttons are what is waited for.
        if (pressing) {
            canceled.current = true;
            cancelShortcutCapture().catch(() => { });
            return;
        }
        canceled.current = false;
        setPressed([]);
        setPressing(true);
        setNotice("");
        // The buttons are only to be heard here, not to work in the modal.
        const page = element.current?.ownerDocument;
        const release = page ? holdGamepad(page) : () => { };
        captureShortcut().then((result) => {
            if (gone.current)
                return;
            if (result?.buttons?.length === 2)
                setPair(result.buttons);
            else if (!canceled.current)
                setNotice(t("shortcut.two"));
        }).catch(() => { }).finally(() => {
            setTimeout(release, RELEASE_ECHO_MS);
            if (!gone.current)
                setPressing(false);
        });
    };
    // Back to what is stored. The focus would go with the button, which has nothing more to do.
    const reset = () => {
        setPair(chosen);
        setNotice("");
        takeSteamFocus(pressButton.current);
    };
    const isTaken = pair.every((name) => taken.includes(name));
    const save = () => store(pair).then((state) => {
        onSaved(state);
        closeModal?.();
    }).catch(() => { });
    const confirm = () => {
        if (pressing || isTaken)
            return;
        if (steamUse(pair) !== "record" || steamRecordingOff()) {
            save();
            return;
        }
        guardOpenEcho();
        DFL.showModal(h(GuardedConfirmModal, {
            strTitle: t("shortcut.warn.title"),
            strDescription: t("shortcut.warn", { buttons: shortcutLabel(pair) }),
            strOKButtonText: t("shortcut.warn.open"),
            strMiddleButtonText: t("shortcut.warn.ignore"),
            onOK: () => save().then(openSteamRecordingSettings),
            onMiddleButton: save,
        }));
    };
    // The other list's button is not offered: the two differ. While buttons are held for it,
    // those are shown, with the second list empty until there is one.
    const held = pressing && pressed.length > 0;
    const list = (index, label) => h("div", { style: { flex: 1, minWidth: 0 } }, h(DFL.Dropdown, {
        menuLabel: t(label),
        rgOptions: buttons.filter((name) => held || name !== pair[1 - index]).map((data) => ({ data, label: h(ButtonGlyph, { key: data, name: data }) })),
        selectedOption: held ? pressed[index] : pair[index],
        strDefaultLabel: "\u00a0",
        disabled: pressing && !held, // dim, but for what is being pressed
        onChange: (option) => setPair((last) => last.map((name, at) => (at === index ? option.data : name))),
    }));
    const use = steamUse(pair);
    const button = (label, onClick, style = { flex: 1, minWidth: 0 }) => h(DFL.DialogButton, { style, onClick }, label);
    return h(DFL.ModalRoot, { closeModal }, h("div", { ref: element, className: DFL.staticClasses.Title, style: MODAL_TITLE }, t(title)), h(DFL.Focusable, { "flow-children": "row", style: { ...ROW, alignItems: "center" } }, list(0, "shortcut.first"), "+", list(1, "shortcut.second"), h("div", { ref: pressButton, style: { flex: "none" } }, button(t(pressing ? "shortcut.waiting" : "shortcut.press"), press, PRESS_BUTTON)), h(DFL.DialogButton, {
        style: RESET_BUTTON, onClick: reset, disabled: pressing || pair.join() === chosen.join(),
        "aria-label": t("shortcut.reset"), onOKActionDescription: t("shortcut.reset"),
    }, h(LineIcon, { shapes: RESET_SHAPES }))), 
    // Without anything else to say, that the game may get the buttons too. Both lines have the
    // height of those with a picture in them: the popup is centered, and would move with theirs.
    h("div", { style: { ...NOTE, minHeight: "34px", margin: "12px 0", color: !pressing && (notice || isTaken || use) ? WARN_COLOR : NOTE.color } }, pressing ? t("shortcut.two") : notice || (isTaken ? t(same) : use ? t("shortcut.steam", { use: t(`shortcut.steam.${use}`) }) : glyphText(t("shortcut.game")))), h("div", { style: { ...NOTE, minHeight: "18px", margin: "-10px 0 10px" } }, pressing ? "" : glyphText(otherControllers(pair))), h(DFL.Focusable, { "flow-children": "row", style: ROW }, button(t("shortcut.save"), confirm), button(t("shortcut.cancel"), () => closeModal?.())));
}
function openShortcut(kind, s, onSaved) {
    const { shortcut_buttons: record, replay_shortcut_buttons: replay } = s.prefs;
    const [chosen, taken] = kind === "replay" ? [replay, record] : [record, replay];
    guardOpenEcho();
    DFL.showModal(h(ShortcutModal, { kind, buttons: s.buttons, chosen, taken, onSaved }));
}

// Layer 6: the panel's tabs, under the record button.

const TABS = ["display", "audio", "replay", "options", "saved"];
// Six teeth, the same from every side: at 10.3 from the middle, with 7.4 between them.
const GEAR = "M9.47 5.05L9.68 1.96L14.32 1.96L14.53 5.05A7.4 7.4 0 0 1 16.76 6.33L19.53 4.98L21.85 8.99L19.29 10.72A7.4 7.4 0 0 1 19.29 13.28L21.85 15.01L19.53 19.02L16.76 17.67"
    + "A7.4 7.4 0 0 1 14.53 18.95L14.32 22.04L9.68 22.04L9.47 18.95A7.4 7.4 0 0 1 7.24 17.67L4.47 19.02L2.15 15.01L4.71 13.28A7.4 7.4 0 0 1 4.71 10.72L2.15 8.99L4.47 4.98L7.24 6.33A7.4 7.4 0 0 1 9.47 5.05z";
// For LineIcon.
const ICONS = {
    display: [["rect", { x: 2.5, y: 4, width: 19, height: 13, rx: 2 }], ["path", { d: "M8 21h8M12 17v4" }]],
    audio: [["path", { d: "M3.5 9.5h3.5L11.5 5.5v13l-4.5-4H3.5z" }], ["path", { d: "M15.5 9a4.2 4.2 0 0 1 0 6" }], ["path", { d: "M18.5 6a8.5 8.5 0 0 1 0 12" }]],
    replay: REPLAY_ICON,
    options: [["path", { d: GEAR }], ["circle", { cx: 12, cy: 12, r: 3 }]],
    saved: [["path", { d: "M21.5 18a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h4.6l2.2 3h8.2a2 2 0 0 1 2 2z" }]],
};
// No rounded corners: at Deck's 1.5 scale some of their half-clear pixels stayed on
// screen where the focus had been.
const STYLE = `
.sr-tabs { display: flex; gap: 2px; margin: -12px 16px 0; border-bottom: 1px solid rgba(255, 255, 255, 0.12); }
.sr-tab { flex: 1 1 0; min-width: 0; box-sizing: border-box; padding: 7px 0 5px; display: flex; flex-direction: column; align-items: center;
    gap: calc(4px * (1 - var(--sr-fold, 0)));
    color: #8b929a; border-bottom: 2px solid transparent; cursor: pointer; }
.sr-tab-label { max-width: 100%; font-size: 12px; font-weight: bold; line-height: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    flex: none; height: calc(14px * (1 - var(--sr-fold, 0))); opacity: calc(1 - var(--sr-fold, 0)); }
.sr-tab.sr-tab-on { color: #fff; border-bottom-color: #1a9fff; }
.sr-tab.gpfocus { color: #0e141b; background: #fff; }
.sr-tab-page { overflow-x: clip; }
.sr-tabs-cover { position: absolute; left: 0; right: 0; bottom: 100%; }`;
// What Steam's own tabs do: the next one's contents come in from its side. Theirs also
// push the last one's out, for 80 ms; here those are gone at once, so that focus never
// has both to go to.
const SLIDE_FROM = "40%";
const SLIDE = { duration: 320, easing: "cubic-bezier(0, 0, 0.1, 1)" };
// The tab last shown, across the panel's rebuilds and sessions.
const TAB_KEY = "screen-recorder.tab";
function loadTab() {
    try {
        // The audio tab was the microphone's before it had the sound's codec too, and
        // the tools had a tab before they went under the settings.
        const saved = (localStorage.getItem(TAB_KEY) ?? "").replace(/^mic$/, "audio").replace(/^tools$/, "options");
        return TABS.includes(saved) ? saved : TABS[0];
    }
    catch {
        return TABS[0];
    }
}
// As the panel shows, Steam puts focus somewhere by place before the control that
// opened a menu or modal has it back: that is no choice of a tab.
const FOCUS_GUARD_MS = 300;
const elements = {};
function useTab() {
    const [tab, setTab] = SP_REACT.useState(loadTab);
    const show = (next) => {
        setTab(next);
        try {
            localStorage.setItem(TAB_KEY, next);
        }
        catch {
            // Only a convenience; the first tab shows next time.
        }
    };
    // L1 and R1 anywhere in the panel, heard as Steam's DOM event on its div, as B is
    // (dropEchoedBack in focus.ts).
    SP_REACT.useEffect(() => {
        const panel = panelTop;
        if (!panel)
            return undefined;
        const onButton = (event) => {
            const step = event.detail?.button === DFL.GamepadButton.BUMPER_LEFT ? -1
                : event.detail?.button === DFL.GamepadButton.BUMPER_RIGHT ? 1 : 0;
            if (!step)
                return;
            event.stopPropagation();
            event.preventDefault();
            const next = TABS[TABS.indexOf(tab) + step];
            playTabSound(!!next);
            if (!next || !elements[next])
                return;
            // First, as the row focused now goes with its tab.
            takeSteamFocus(elements[next]);
            show(next);
        };
        panel.addEventListener("vgp_onbuttondown", onButton);
        return () => panel.removeEventListener("vgp_onbuttondown", onButton);
    }, [tab]);
    return [tab, show];
}
// The shown tab's contents, under the tabs. Only a change of tab moves them, not the
// panel coming up or back from a menu.
// onTap: a finger lifted on them, not after dragging (a drag cancels the pointer).
// A touch puts focus on a row without the tabs on the way, as the gamepad has.
function TabPage({ tab, onTap, children }) {
    const page = SP_REACT.useRef(null);
    const last = SP_REACT.useRef(tab);
    SP_REACT.useLayoutEffect(() => {
        const step = TABS.indexOf(tab) - TABS.indexOf(last.current);
        last.current = tab;
        if (!step)
            return;
        page.current?.animate?.([
            { transform: `translateX(${step > 0 ? "" : "-"}${SLIDE_FROM})`, opacity: 0 },
            { transform: "none", opacity: 1 },
        ], SLIDE);
    }, [tab]);
    return h("div", { className: "sr-tab-page", onPointerUp: onTap }, h("div", { key: tab, ref: page }, children));
}
// The names and the gap above them, folded away as the panel scrolls on past where
// the tabs were pinned (--sr-fold, 0 to 1, set by the panel as it scrolls). The row
// keeps its place in the panel with a margin as tall as what is folded, so nothing
// under it moves but with the scrolling. The 4 px under the tabs is in that margin
// too: as their own, it collapsed into it, and the page jumped by it as they folded.
const TAB_FOLD_PX = 18;
// As the names fold, the row also goes up to the record card over it, from where it
// stuck (the panel's 12 px under it) to right under it, the room between them going
// with it: the panel folds them over both, so what is under the row still moves with
// the scrolling.
const TAB_GAP_FOLD_PX = 12;
function foldTabs(row, fold) {
    row?.style?.setProperty?.("--sr-fold", String(fold));
}
// stickAt: where the row stays as the panel scrolls, under the record card pinned
// over it; null until the panel has measured where that is.
// stuck: it is there now, over what scrolls up. It then covers as much above it
// (cover, the room between it and the card, less what has folded), where what
// scrolls up would show.
// pin: scrolls them up to where they stay, for focus on them while pinned.
// news: what is new behind a tab, by the tab: it has a dot (DottedIcon's label and color).
function TabRow({ tab, onTab, news = {}, stickAt = null, stuck = false, cover = 0, rowRef, pin }) {
    const [drawnAt] = SP_REACT.useState(Date.now);
    const onFocus = (id) => {
        if (id !== tab && Date.now() - Math.max(drawnAt, panelShownAt) >= FOCUS_GUARD_MS)
            onTab(id);
    };
    // In a group as the record button's: the panel's top shows with the tabs.
    const style = stickAt === null ? { marginBottom: "4px" } : {
        position: "sticky", top: `calc(${stickAt}px - ${TAB_GAP_FOLD_PX}px * var(--sr-fold, 0))`, zIndex: 3, background: PANEL_BACKGROUND, ...(stuck ? { boxShadow: PINNED_SHADOW } : {}),
        marginBottom: `calc(4px + ${TAB_FOLD_PX}px * var(--sr-fold, 0))`,
    };
    return h("div", { ref: rowRef, style }, h("style", null, STYLE), stuck && cover > 0 ? h("div", { className: "sr-tabs-cover", style: { height: `max(0px, calc(${cover}px - ${TAB_GAP_FOLD_PX}px * var(--sr-fold, 0)))`, background: PANEL_BACKGROUND } }) : null, (stickAt !== null && pin ? (row) => PinnedGroup(pin, row) : TopGroup)(h(DFL.Focusable, {
        className: "sr-tabs",
        role: "tablist",
        "flow-children": "row",
        // From above and below to the tab that is shown, not to the nearest.
        navEntryPreferPosition: DFL.NavEntryPositionPreferences.PREFERRED_CHILD,
    }, TABS.map((id) => h(DFL.Focusable, {
        key: id,
        ref: (element) => { elements[id] = element; },
        className: id === tab ? "sr-tab sr-tab-on" : "sr-tab",
        role: "tab",
        "aria-selected": id === tab,
        preferredFocus: id === tab,
        noFocusRing: true,
        onGamepadFocus: () => onFocus(id),
        onActivate: () => onTab(id),
        onClick: () => onTab(id),
    }, news[id] ? h(DottedIcon, { shapes: ICONS[id], ...news[id] }) : h(LineIcon, { shapes: ICONS[id] }), h("div", { className: "sr-tab-label" }, t(`tab.${id}`)))))));
}

// Layer 6: the color test pattern.

// A full-screen color test pattern over the Steam UI, to compare captures with
// known values. Drawn at the screen's real pixel size; tap or wait to close it.
const PATTERN_ID = "screen-recorder-test-pattern";
const PATTERN_SECONDS = 60;
function drawTestPattern(ctx, width, height) {
    const y = (v) => Math.round(v * height / 800);
    const bars = (top, bottom, level) => {
        const colors = [[1, 1, 1], [1, 1, 0], [0, 1, 1], [0, 1, 0], [1, 0, 1], [1, 0, 0], [0, 0, 1], [0, 0, 0]];
        colors.forEach(([r, g, b], n) => {
            ctx.fillStyle = `rgb(${r * level}, ${g * level}, ${b * level})`;
            const x0 = Math.round(n * width / colors.length);
            ctx.fillRect(x0, y(top), Math.round((n + 1) * width / colors.length) - x0, y(bottom) - y(top));
        });
    };
    const steps = (top, bottom, values) => {
        values.forEach((v, n) => {
            ctx.fillStyle = `rgb(${v}, ${v}, ${v})`;
            const x0 = Math.round(n * width / values.length);
            ctx.fillRect(x0, y(top), Math.round((n + 1) * width / values.length) - x0, y(bottom) - y(top));
        });
    };
    const ramp = (top, bottom, [r, g, b]) => {
        for (let x = 0; x < width; x++) {
            const v = Math.round(x * 255 / (width - 1));
            ctx.fillStyle = `rgb(${v * r}, ${v * g}, ${v * b})`;
            ctx.fillRect(x, y(top), 1, y(bottom) - y(top));
        }
    };
    bars(0, 180, 255);
    bars(180, 300, 191);
    steps(300, 420, Array.from({ length: 16 }, (_, n) => Math.round(n * 255 / 15)));
    steps(420, 500, Array.from({ length: 16 }, (_, n) => n * 2));
    steps(500, 580, Array.from({ length: 16 }, (_, n) => 225 + n * 2));
    ramp(580, 650, [1, 1, 1]);
    ramp(650, 700, [1, 0, 0]);
    ramp(700, 750, [0, 1, 0]);
    ramp(750, 800, [0, 0, 1]);
}
function showTestPattern() {
    const win = DFL.findSP?.()?.window ?? window;
    const doc = win.document;
    doc.getElementById(PATTERN_ID)?.remove();
    const overlay = doc.createElement("div");
    overlay.id = PATTERN_ID;
    overlay.style.cssText = "position:fixed;inset:0;z-index:2147483647;background:#000;cursor:none;";
    const canvas = doc.createElement("canvas");
    const ratio = win.devicePixelRatio || 1;
    canvas.width = Math.round(win.innerWidth * ratio);
    canvas.height = Math.round(win.innerHeight * ratio);
    canvas.style.cssText = "width:100%;height:100%;display:block;image-rendering:pixelated;";
    drawTestPattern(canvas.getContext("2d"), canvas.width, canvas.height);
    overlay.append(canvas);
    let timer = null;
    const close = () => {
        clearTimeout(timer);
        overlay.remove();
    };
    overlay.addEventListener("pointerdown", close);
    timer = setTimeout(close, PATTERN_SECONDS * 1000);
    doc.body.append(overlay);
    DFL.Navigation?.CloseSideMenus?.();
}

// Layer 6: a new version of the plugin: its card in the Settings tab, and the window with
// its release notes, from which it is updated. The backend finds, downloads and checks it
// (find_update and prepare_update in main.py), and Decky asks once more and installs it.

const ASK_MS = 1000;
const RULE = "1px solid rgba(255, 255, 255, 0.12)";
const UPDATE_ICON = [["path", { d: "M12 3v11.5M7 10l5 5 5-5" }], ["path", { d: "M4 16.5v2.5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2.5" }]];
// The button in Steam's blue; focused, it is white as any of Steam's.
const CARD_CSS = `.sr-update-open { display: flex !important; align-items: center; justify-content: center; gap: 7px; width: 100% !important; min-width: 0 !important; height: 32px; min-height: 0 !important; margin-top: 8px !important; padding: 0 12px !important; font-size: 14px !important; line-height: 20px !important; }
.sr-update-open:not(.gpfocus):not(:hover) { background: #1a9fff !important; color: #ffffff !important; }`;
// At the top of the Settings tab while there is a new version. Open to a press while
// recording too: its notes can be read then.
function UpdateCard({ s }) {
    return h("div", { style: { margin: "4px 0 10px", padding: "10px 12px", borderRadius: "4px", background: "rgba(26, 159, 255, 0.14)" } }, h("style", null, CARD_CSS), 
    // The two under each other where they are too long for a line, a pre-release's, and
    // not broken at its "-".
    h("div", { style: { display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "baseline", columnGap: "8px", whiteSpace: "nowrap", fontSize: "14px", lineHeight: "20px", fontWeight: 600, color: "#ffffff" } }, t("update.new", { version: s.update.version }), h("span", { style: { ...NOTE, fontWeight: 400 } }, t("update.current", { version: s.update.installed }))), s.update.error ? h("div", { style: { ...NOTE, marginTop: "2px", color: ERROR_COLOR } }, t("update.failed")) : null, h(Slot, { id: "update", menu: true }, h(DFL.DialogButton, { className: "sr-update-open", onClick: () => openUpdate(s) }, h(LineIcon, { shapes: UPDATE_ICON, size: 16 }), h("span", null, t("update")))));
}
// What the button that looks for one says under its name.
function updateLine(update) {
    if (update.step === "checking")
        return t("update.checking");
    if (update.check_error)
        return t(`update.check.${update.check_error}`);
    if (update.version)
        return t("update.new", { version: update.version });
    return t(update.checked ? "update.latest" : "update.unchecked");
}
const inline = (parts) => parts.map(({ text, bold }, key) => (bold ? h("b", { key, style: { color: "#ffffff" } }, text) : text));
// Gone where it does not load: the notes say the same in words.
function NoteImage({ url, alt }) {
    const [failed, setFailed] = SP_REACT.useState(false);
    return failed ? null : h("img", { src: url, alt, style: { display: "block", width: "100%", borderRadius: "4px", marginBottom: "14px" }, onError: () => setFailed(true) });
}
// Drawn as text throughout: nothing in the notes gets into Steam's page as HTML.
function noteBlock(block, key) {
    if (block.kind === "image")
        return h(NoteImage, { key: block.url, url: block.url, alt: block.alt });
    if (block.kind === "heading") {
        return h("div", { key, style: { fontSize: "16px", lineHeight: "22px", fontWeight: 700, color: "#ffffff", margin: key ? "14px 0 6px" : "0 0 6px" } }, inline(block.parts));
    }
    if (block.kind === "item") {
        return h("div", { key, style: { display: "flex", gap: "8px", marginLeft: block.deep ? "18px" : 0, marginBottom: "6px" } }, h("span", { style: { color: "#8b929a" } }, block.deep ? "◦" : "•"), h("div", { style: { flex: 1, minWidth: 0 } }, inline(block.parts)));
    }
    if (block.kind === "table") {
        const columns = Math.max(...block.rows.map((row) => row.length));
        return h("div", { key, style: { display: "grid", gridTemplateColumns: `1.6fr repeat(${columns - 1}, 1fr)`, margin: "4px 0 10px", fontSize: "13px", lineHeight: "18px" } }, block.rows.flatMap((row, line) => Array.from({ length: columns }, (_, at) => h("div", {
            key: `${line}-${at}`, style: { padding: "4px 8px 4px 0", borderBottom: RULE, color: line ? "#dcdedf" : "#8b929a" },
        }, inline(row[at] ?? [])))));
    }
    return h("div", { key, style: { marginBottom: "8px" } }, inline(block.parts));
}
const BUTTON = { width: "auto", minWidth: "150px", height: "40px", minHeight: 0, flex: "none", padding: "0 18px" };
const STICK_SPEED = 0.25; // of Steam's count: about 1100 pixels a second at most
// The notes' scroll bar, which is white while they have the focus: up and down scroll them
// then. Steam hides every scroll bar in game mode.
const NOTES_CSS = `.sr-notes { border-top: ${RULE}; border-bottom: ${RULE}; max-height: 50vh; scrollbar-width: auto !important; }
.sr-notes::-webkit-scrollbar { display: block !important; width: 4px; }
.sr-notes::-webkit-scrollbar-track { display: block !important; margin: 4px 0; border-radius: 2px; background: rgba(255, 255, 255, 0.08); }
.sr-notes::-webkit-scrollbar-thumb { border: 0; border-radius: 2px; background: rgba(255, 255, 255, 0.3); }
.sr-notes:has(.gpfocus)::-webkit-scrollbar-track { background: rgba(255, 255, 255, 0.2); }
.sr-notes:has(.gpfocus)::-webkit-scrollbar-thumb { background: #ffffff; }`;
// notes: get_update_notes'. s: the panel's last state, until this has asked for its own.
// error: why the last try did not go through, where the window comes back for that.
function UpdateModal({ notes: opened, s: known, error: failed = "", closeModal }) {
    const [notes, setNotes] = SP_REACT.useState(opened);
    const [s, setS] = SP_REACT.useState(known);
    const [error, setError] = SP_REACT.useState(failed);
    const [getting, setGetting] = SP_REACT.useState(false);
    // Closed while it was downloaded: Decky is not asked then.
    const open = SP_REACT.useRef(true);
    SP_REACT.useEffect(() => {
        markModalShown();
        open.current = true;
        const ask = () => getState().then((next) => { if (open.current)
            setS(next); }).catch(() => { });
        ask();
        const timer = setInterval(ask, ASK_MS);
        return () => { open.current = false; clearInterval(timer); };
    }, []);
    // The right stick scrolls the notes too, wherever the focus is.
    const text = SP_REACT.useRef(null);
    SP_REACT.useEffect(() => {
        let top = 0;
        return onStickScroll((by) => {
            const box = text.current?.closest(".sr-notes");
            if (!box)
                return;
            // The box keeps whole pixels only: slow pushes add up here.
            if (Math.abs(box.scrollTop - top) > 1)
                top = box.scrollTop;
            top = Math.max(0, Math.min(box.scrollHeight - box.clientHeight, top + by * STICK_SPEED));
            box.scrollTop = top;
        });
    }, []);
    // As tall as the player's window, so that the buttons stay on the screen however long
    // the notes are.
    SP_REACT.useLayoutEffect(() => {
        const box = text.current?.closest(".sr-notes");
        return box ? fitDialogHeight(box) : undefined;
    }, [notes.version]);
    // Notes that all fit have no scroll bar to show the focus with, and nothing to do with
    // it. Pictures come in later, and what the window says takes room from them.
    const [scrolls, setScrolls] = SP_REACT.useState(true);
    SP_REACT.useEffect(() => {
        const box = text.current?.closest(".sr-notes");
        if (!box)
            return;
        const look = () => setScrolls(box.scrollHeight > box.clientHeight);
        const sizes = new box.ownerDocument.defaultView.ResizeObserver(look);
        sizes.observe(box);
        sizes.observe(text.current);
        look();
        return () => sizes.disconnect();
    }, [notes.version]);
    // They have the focus as the window opens, to be read first; from notes that cannot
    // keep it, it goes on to Update, or Later while that is locked.
    const buttons = SP_REACT.useRef(null);
    SP_REACT.useEffect(() => {
        const box = text.current?.closest(".sr-notes");
        if (scrolls || !box)
            return;
        const held = box.closest(".DialogContent")?.querySelector(".gpfocus");
        if (!held || box.contains(held))
            takeSteamFocus(buttons.current?.querySelectorAll("button")[locked ? 1 : 0]);
    }, [scrolls]);
    const locked = !!s.update.busy && !getting;
    const busy = getting || s.update.step === "getting";
    const update = async () => {
        if (busy || locked)
            return;
        setGetting(true);
        setError("");
        try {
            const got = await prepareUpdate(notes.version);
            if (!open.current)
                return;
            if (got.error === "changed") {
                // The notes to read are another version's now, or it was taken back.
                const next = await getUpdateNotes();
                if (next.version)
                    setNotes(next);
                setError(next.version ? "changed" : "withdrawn");
            }
            else if (got.error === "busy")
                setS(await getState()); // begun just now: locked, which says so
            else if (got.error)
                setError(got.error);
            else {
                closeModal?.();
                await askDecky(got, notes, s);
            }
        }
        catch {
            setError("unknown");
        }
        finally {
            setGetting(false);
        }
    };
    // Why the button is off first, then what the last try came to.
    const say = locked ? t(s.transfer?.running ? "update.locked.transfer" : "update.locked")
        : error ? t(`update.err.${error}`)
            : s.replay?.state === "on" ? t("update.replay") : "";
    const quiet = locked || !error || error === "changed";
    return h(DFL.ModalRoot, { closeModal }, h("div", { style: { display: "flex", alignItems: "baseline", gap: "10px", marginBottom: "12px" } }, h("div", { className: DFL.staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: 0, paddingLeft: 0 } }, t("update.new", { version: notes.version })), h("div", { style: { fontSize: "14px", color: "#8b929a" } }, t("update.current", { version: s.update.installed }))), h("style", null, NOTES_CSS), 
    // Up and down scroll it, and leave it at its ends, while something in it has the
    // focus and not itself: its whole text, as one.
    h(DFL.ScrollPanelGroup, { key: notes.version, className: "sr-notes", focusable: false, scrollStepPercent: 50, style: { overflowY: "auto" } }, h(DFL.Focusable, { ref: text, className: "sr-notes-text", focusable: scrolls, autoFocus: !failed, noFocusRing: true, style: {
            padding: "12px 10px 4px 0", fontSize: "14px", lineHeight: "20px", color: "#dcdedf", overflowWrap: "anywhere",
        } }, parseNotes(notesIn(notes.notes, LANG)).map(noteBlock))), say ? h("div", { style: { marginTop: "10px", fontSize: "13px", lineHeight: "18px", color: quiet ? NOTE.color : ERROR_COLOR } }, say) : null, h(DFL.Focusable, { ref: buttons, "flow-children": "row", style: { display: "flex", gap: "10px", marginTop: "12px" } }, 
    // Not disabled while it works, which would take the focus from it.
    h(DFL.DialogButton, { autoFocus: !!failed, style: { ...BUTTON, ...(busy ? { opacity: 0.6 } : {}) }, disabled: locked, onClick: update }, t(busy ? "update.getting" : error && !quiet ? "update.again" : "update")), h(DFL.DialogButton, { style: BUTTON, onClick: () => closeModal?.() }, t("update.later")), h("div", { style: { flex: 1 } }), h(DFL.DialogButton, { style: BUTTON, onClick: () => {
            closeModal?.();
            DFL.Navigation?.CloseSideMenus?.();
            DFL.Navigation?.NavigateToExternalWeb?.(notes.page);
        } }, t("update.page"))));
}
// Decky's own window comes up, asks, and installs it. Where Decky cannot be asked, the
// zip goes where the user can install it from, and the window comes back to say so.
async function askDecky(got, notes, s) {
    try {
        await installThroughDecky(got);
    }
    catch {
        const { path } = await handOverUpdate().catch(() => ({ path: "" }));
        DFL.showModal(h(UpdateModal, { notes, s, error: path ? "decky" : "nowhere" }));
    }
}
function openUpdate(s) {
    getUpdateNotes().then((notes) => {
        if (!notes.version)
            return;
        guardOpenEcho();
        DFL.showModal(h(UpdateModal, { notes, s }));
    }).catch(() => { });
}

// Layer 6: toasts, the watch that raises them, and the icons in Decky's list and Steam's header.
const WATCH_MS = 2000;
// With state events, which a lost connection drops, asking only makes up for those.
const EVENT_WATCH_MS = 5000;
// The Quick Access menu builds the panel anew each time it opens, and Steam puts
// focus back by place: drawn first without its rows, focus would land elsewhere,
// so the panel is drawn from its last state right away.
let cachedState = null;
function rememberState(state) {
    cachedState = state;
}
// Of the instant replay: an answer has it in one (replay_view), an event by itself.
const replayState = (s) => s?.replay?.state ?? s?.replay ?? "off";
const replaySaving = (s) => !!(s?.replay_saving ?? s?.replay?.saving);
const headerOf = (s) => (s?.capturing ? "recording" : replayState(s) === "on" ? "replay" : "");
const headerListeners = new Set();
// The newest state the icon has shown, and the newest the watch has read: an
// answer that comes after a newer event must not undo it.
let iconSeq = 0;
let iconHeader = null;
let watchSeq = 0;
// The plugin's new version, "" for none, for the icon in Decky's list, told along with the
// header's. An answer has it in one (update_view), an event by itself.
const versionOf = (s) => s?.update?.version ?? s?.update ?? "";
let newVersion = "";
const versionListeners = new Set();
function notifyHeader(state) {
    if (state?.seq < iconSeq)
        return;
    iconSeq = state?.seq ?? iconSeq;
    const header = headerOf(state);
    iconHeader = header;
    headerListeners.forEach((listener) => listener(header));
    newVersion = versionOf(state);
    versionListeners.forEach((listener) => listener(newVersion));
}
function useHeader() {
    const [header, setHeader] = SP_REACT.useState(headerOf(cachedState));
    SP_REACT.useEffect(() => {
        headerListeners.add(setHeader);
        // Newer than the panel's last state, where an event came since.
        if (iconHeader !== null)
            setHeader(iconHeader);
        getState().then(notifyHeader).catch(() => { });
        return () => { headerListeners.delete(setHeader); };
    }, []);
    return header;
}
// In Steam's header (addHeaderIcon): as Steam's own it can be focused, turns white then,
// and stops the recording when pressed, or saves the replay. The recording's dot blinks
// as Steam's does each time the header comes up: out and back three times, then it
// stays. The replay's, there for hours, does not.
const HEADER_ICON_STYLE = `
.sr-header-icon { width: 40px; height: 40px; display: flex; align-items: center; justify-content: center; cursor: pointer; color: #fff; }
.sr-header-icon:hover { background: #ffffff4d; }
.sr-header-icon.gpfocus { background: #fff; color: #0e141b; }
.sr-header-dot { animation: sr-header-blink 1.5s cubic-bezier(0.5, 0, 1, 1) 6 alternate; }
@keyframes sr-header-blink { from { opacity: 1; } to { opacity: 0; } }`;
function HeaderButton({ label, onPress, children }) {
    const element = SP_REACT.useRef(null);
    SP_REACT.useLayoutEffect(() => () => {
        // Gone while focused, as after a press: the battery next to it takes the
        // focus, which would else be nowhere.
        const next = element.current?.classList.contains("gpfocus") && element.current.nextElementSibling;
        if (next)
            setTimeout(() => takeSteamFocus(next));
    }, []);
    return h(DFL.Focusable, {
        ref: element,
        className: "sr-header-icon",
        noFocusRing: true,
        role: "button",
        "aria-label": label,
        onOKActionDescription: label,
        onActivate: onPress,
    }, h("style", null, HEADER_ICON_STYLE), children);
}
function HeaderIcon() {
    const header = useHeader();
    if (!header)
        return null;
    if (header === "recording") {
        return h(HeaderButton, { key: "stop", label: t("action.stop"), onPress: () => { stopRecording().catch(() => { }); } }, h("div", { className: "sr-header-dot", style: { ...DOT, background: "#d94126", border: "0.5px solid #000", boxShadow: "0 0 4px 4px #ff000040" } }));
    }
    return h(HeaderButton, { key: "replay", label: t("replay.save.clip"), onPress: () => { askReplay(); } }, h(LineIcon, { shapes: REPLAY_ICON }));
}
// The same while recording: Steam's header, above the list, tells that. With a dot while
// there is a new version of the plugin.
function PluginListIcon() {
    const [version, setVersion] = SP_REACT.useState(newVersion);
    SP_REACT.useEffect(() => {
        versionListeners.add(setVersion);
        setVersion(newVersion);
        return () => { versionListeners.delete(setVersion); };
    }, []);
    return h("span", { style: { display: "flex" } }, version
        ? h(DottedIcon, { shapes: shutter(), size: "1em", color: NEW_COLOR, label: t("update.new", { version }) })
        : h(LineIcon, { shapes: shutter(), size: "1em" }));
}
function toast(title, body, silent = false) {
    toaster?.toast?.({ title, body, ...(silent ? { playSound: false } : {}) });
}
// Toasts must also work with the Quick Access menu closed, when the panel is gone.
// The backend is asked only while a recording runs and for a short while after it
// is saved, not the whole time the plugin is loaded.
const WATCH_IDLE_MS = 10000;
let watchTimer = null;
let watchPeriod = 0;
// Whether the backend, as it last answered, sends state events.
let backendSends = false;
let watchIdleSince = 0;
let seenFinished = null;
let seenErrorCount = null;
let seenEnded = null;
let seenShortcutStarts = null;
let seenReplayRequests = null;
let seenReplaysSaved = null;
let seenScreenshots = null;
// The replay goes on for hours, and tells of itself with events: it is asked about only
// while a clip is saved, or where there are no events.
const busy = (s) => s.status !== "idle" || replaySaving(s)
    || (["starting", "on"].includes(replayState(s)) && !(eventsHeard() && backendSends));
// From before the first frame.
// An answer has the method among its prefs, an event by itself (watch_state).
const recordsKms = (s) => ["starting", "recording"].includes(s.status)
    && (s.method || s.prefs?.method) === "kms";
// Not with the original colors off, which leaves the screen as it is: for as long as the
// replay goes on, that is Steam's blur too.
const keepsKms = (s) => ["starting", "on"].includes(replayState(s)) && (s.method || s.prefs?.method) === "kms"
    && (s.original_colors || s.prefs?.original_colors) !== "off";
// One state, asked for or told: raises the toasts for what changed since the last
// one. They are totals, so a state seen twice, or one missed, changes nothing but
// when. Quiet outside a watch: only what was seen is brought up to date.
function observe(s, quiet) {
    if (s.seq < watchSeq)
        return;
    watchSeq = s.seq ?? watchSeq;
    holdMenuBlur(recordsKms(s) || keepsKms(s));
    holdSystemButtons(!!s.shortcut_held);
    const sounds = s.sounds ?? s.prefs?.sounds ?? {};
    if (!quiet && sounds.stop && seenEnded !== null && s.ended > seenEnded)
        playRecordingSound("stop");
    seenEnded = s.ended;
    // The shortcut started one: what the record button does here, done here.
    if (!quiet && seenShortcutStarts !== null && s.shortcut_starts > seenShortcutStarts) {
        if (sounds.start)
            playRecordingSound("start");
        if (s.close_on_start ?? s.prefs?.close_on_start)
            DFL.Navigation?.CloseSideMenus?.();
    }
    seenShortcutStarts = s.shortcut_starts;
    // The replay goes on without a watch, so what comes of it is told without one too:
    // the sound as a clip is asked for, by whatever button, and a toast once it is saved.
    if (sounds.replay && seenReplayRequests !== null && s.replay_requests > seenReplayRequests)
        playRecordingSound("highlight");
    seenReplayRequests = s.replay_requests;
    const clips = seenReplaysSaved !== null ? Math.max(s.replays_saved - seenReplaysSaved, 0) || 0 : 0;
    seenReplaysSaved = s.replays_saved;
    // Only one saved as asked can go untold.
    const told = (s.saved_toast ?? s.prefs?.saved_toast) !== false;
    const newError = seenErrorCount !== null && s.error && s.error_count > seenErrorCount;
    const replayFailed = newError && s.error.startsWith("replay_");
    // Saved, but not where it was to be: that instead of its name.
    const elsewhere = replayFailed && s.error === "replay_elsewhere";
    if (elsewhere)
        toast(t("toast.replay"), t(`err.${s.error}`), sounds.replay && !!clips);
    else if (clips && told)
        toast(t("toast.replay"), basename(s.last_file), sounds.replay);
    // One that had waited for its drive is no clip of clips, and is told just now.
    const saved = seenFinished !== null ? Math.max(s.finished - seenFinished - (clips || Number(elsewhere)), 0) : 0;
    if (replayFailed && !elsewhere)
        toast(t("toast.replay.failed"), t(`err.${s.error}`));
    // A screenshot of an HDR game, at any time as well: "late" or "failed".
    const shot = s.screenshot;
    if (seenScreenshots !== null && shot?.count > seenScreenshots)
        toast(t(`toast.shot.${shot.what}`), t(`toast.shot.${shot.what}.note`));
    seenScreenshots = shot?.count ?? null;
    const failed = newError && !replayFailed;
    if (!quiet) {
        // The stop sound has just said it.
        // One a sleep ended is saved as any other, with that instead of its name (SAVED_NOTES).
        const noted = failed && SAVED_NOTES.includes(s.error);
        if (saved && (noted || told))
            toast(t("toast.saved"), noted ? t(`err.${s.error}`) : basename(s.last_file), sounds.stop);
        if (failed && !(noted && saved))
            toast(t("toast.failed"), t(`err.${s.error}`));
    }
    notifyHeader(s);
    seenFinished = s.finished;
    seenErrorCount = s.error_count;
    if (busy(s)) {
        watchIdleSince = 0;
    }
    else if (!watchIdleSince) {
        watchIdleSince = Date.now();
    }
    else if (Date.now() - watchIdleSince >= WATCH_IDLE_MS) {
        stopWatching();
    }
}
function checkRecording() {
    return getState().then((s) => {
        if (!(s.seq < watchSeq))
            backendSends = s.events === true;
        observe(s, false);
        setWatchPeriod();
        return s;
    }).catch(() => null);
}
// Save what the replay keeps: the header's icon and the panel's button. Its answer is
// observed as an event would be, for where there are none.
function askReplay() {
    return saveReplay().then(({ state }) => {
        stateTold(state);
        return state;
    }).catch(() => null);
}
// A state the backend sent. One that shows work starts the watch, as an answer
// would; outside a watch nothing is raised, as nothing was asked for then.
function stateTold(s) {
    if (busy(s))
        watchRecording();
    observe(s, !watchTimer);
}
const period = () => eventsHeard() && backendSends ? EVENT_WATCH_MS : WATCH_MS;
// A running watch takes the period that fits what the backend last said.
function setWatchPeriod() {
    if (!watchTimer || watchPeriod === period())
        return;
    clearInterval(watchTimer);
    watchPeriod = period();
    watchTimer = setInterval(checkRecording, watchPeriod);
}
function watchRecording() {
    if (watchTimer)
        return;
    watchIdleSince = 0;
    watchPeriod = period();
    watchTimer = setInterval(checkRecording, watchPeriod);
}
function stopWatching() {
    clearInterval(watchTimer);
    watchTimer = null;
}

// Layer 7: the Quick Access panel.

// A slider moves at once; the backend hears the value once it stops moving.
// Until the backend has stored it, states from polls (or from saving an earlier
// value) still carry the old number and would make the slider jump back, so the
// value being set wins over theirs. One entry per slider, by pref name.
const SLIDER_SAVE_MS = 300;
const sliderTimers = {};
const pendingPrefs = {};
function saveSlider(key, save, value, current, setS) {
    pendingPrefs[key] = value;
    setS(current, current.received_at);
    clearTimeout(sliderTimers[key]);
    sliderTimers[key] = setTimeout(() => save(value).then((saved) => {
        // No newer value since: the backend's is right again, also where it kept another (the
        // peak's top follows the display, and what is being recorded changes nothing).
        if (pendingPrefs[key] === value)
            delete pendingPrefs[key];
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
function Note({ color, children }) {
    return h("div", { style: { ...NOTE, ...(color ? { color } : {}) } }, children);
}
// Steam's color for a disabled Field's description (read from its stylesheet,
// 2026-11-19); a note under a disabled dropdown matches the toggles' own lines.
const DISABLED_NOTE_COLOR = "rgb(103, 112, 123)";
// Errors of a save folder whose drive is gone, under which Mount Again shows
// when the folder is on a card or USB drive (the state's output_removable).
const DRIVE_ERRORS = ["drive_removed", "output_missing", "remount_failed"];
// first: at the top of a tab, as far from the tabs, 4 px over the page, as from its line.
function OptionNote({ divider, disabled, first, children }) {
    return h("div", { style: {
            ...NOTE,
            ...(disabled ? { color: DISABLED_NOTE_COLOR } : {}),
            ...(first ? { paddingTop: "8px" } : {}),
            ...(divider ? { paddingBottom: "12px", borderBottom: "1px solid rgba(255, 255, 255, 0.12)" } : {}),
        } }, children);
}
// The record button's as a camera's shutter; the last recording's, a video, and the
// list's, a stack of them; the save folder's, with the pencil that changes it.
const BUTTON_ICONS = {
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
const buttonIcon = (icon, news = "") => (news ? h(DottedIcon, { shapes: BUTTON_ICONS[icon], label: news }) : h(LineIcon, { shapes: BUTTON_ICONS[icon] }));
function IconLabel({ icon, news = "", children }) {
    return h("div", { style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "9px" } }, icon ? buttonIcon(icon, news) : null, h("span", null, children));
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
function RecordCard({ action = "", icon = action, title, notes = [], timer = null, capturing = false, toneOf = "", narrow = false, mic = false, onPress }) {
    const foldedMic = mic ? h("div", { className: "sr-record-mic", "aria-hidden": true }, micSign()) : null;
    const tone = RECORD_CARD_TONES[(toneOf || (capturing ? "capturing" : action === "start" ? "start" : "other"))];
    return h(DFL.Focusable, {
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
        onActivate: () => { if (action)
            onPress(); },
        onClick: () => { if (action)
            onPress(); },
        style: {
            ...CARD, justifyContent: "flex-start", gap: narrow ? "9px" : "12px",
            padding: `calc(10px - 4px * var(--sr-card-fold, 0)) ${narrow ? "8px" : "14px"} calc(10px - 4px * var(--sr-card-fold, 0)) ${narrow ? "12px" : "14px"}`,
            minHeight: `calc(${RECORD_CARD_HEIGHT}px - ${RECORD_CARD_HEIGHT - RECORD_CARD_FOLDED}px * var(--sr-card-fold, 0))`,
            height: "var(--sr-card-height, auto)",
            background: tone.background, "--sr-edge": tone.edge, "--sr-edge-faint": tone.faint,
        },
    }, h("style", null, RECORD_CARD_STYLE), icon ? h("div", { className: "sr-record-icon", style: { display: "flex", color: "#ffffff", opacity: action ? 1 : 0.4 } }, h(LineIcon, { shapes: BUTTON_ICONS[icon], size: 30 })) : null, 
    // While recording the timer stands for the title, the card's color and sign
    // telling what it is: beside the notes it left them too narrow for 1920x1080.
    h("div", { style: { flex: 1, minWidth: 0 } }, timer === null
        ? h("div", { className: "sr-record-title", style: { ...TITLE_LINE, fontWeight: "bold", lineHeight: "24px", ...(action === "start" ? { fontSize: "16px" } : {}), color: action || capturing ? "#ffffff" : "#d6dade" } }, title, foldedMic)
        : h("div", { className: "sr-record-title", style: { ...TITLE_LINE, fontSize: "22px", lineHeight: "26px", fontWeight: "bold", fontVariantNumeric: "tabular-nums", color: RECORDING_COLOR } }, timer, foldedMic), 
    // Measured inside: the box's own height would stay on as its notes changed.
    h("div", { className: "sr-record-notes" }, h("div", null, ...notes))));
}
// The end of the card's lines on what is recorded: the microphone's sign where it is too.
const withMic = (mic, line) => (mic
    ? h("div", { style: { display: "flex", alignItems: "center", gap: "5px" } }, line, h("div", { role: "img", "aria-label": t("mic"), style: { display: "flex" } }, micSign()))
    : line);
// Folds the pinned record card (in block) for the panel scrolled to scrollTop; the
// values go on the panel, for the card and the room under it.
function foldRecordCard(block, scrollTop) {
    const card = block?.querySelector(".sr-record-card");
    if (!card || !block.parentElement)
        return;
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
function givePageRoom(panel, scroller, needed, room) {
    const give = (px) => { panel?.style.setProperty("--sr-page-room", `${px}px`); };
    let given = room;
    if (scroller.scrollHeight <= scroller.clientHeight)
        give(given += scroller.clientHeight);
    const now = pageRoom(needed, scroller.scrollHeight, scroller.clientHeight, given);
    if (now !== given)
        give(now);
    return now;
}
// A button that also tells what it is about, under its name. Fainter by opacity: a
// focused button is light, its text dark. Into the button's wide sides, for long paths;
// without an icon it stands by itself, not on a button.
const DETAIL = { fontSize: "12px", lineHeight: "16px", opacity: 0.7 };
// open: for a button that unfolds what is under it, whether it has (the bar MENU_STYLE
// draws at its left then).
function DetailLabel({ icon, news = "", name, side, open, children }) {
    return h("div", { className: open ? "sr-unfolded" : undefined, style: { display: "flex", alignItems: "center", gap: "10px", margin: icon ? "0 -10px" : 0, textAlign: "left" } }, icon ? buttonIcon(icon, news) : null, h("div", { style: { flex: 1, minWidth: 0 } }, h("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "14px", lineHeight: "20px" } }, h("span", null, name), side ? h("span", { style: { ...DETAIL, whiteSpace: "nowrap" } }, side) : null), h("div", { style: { ...DETAIL, overflowWrap: "anywhere" } }, children)), open === undefined ? null : h("div", { style: { display: "flex", transform: open ? "rotate(180deg)" : "none", transition: "transform 0.2s" } }, h(Chevron)));
}
// A dropdown lower than Steam's (a 40 px button in a 60 px row), with the mark the
// lists of buttons have in place of Steam's triangle, which the style hides. Steam's
// own class names change, so the row and the button are found by where they are.
// Steam also keeps the button to half the row, where the mark of a longer choice is cut off.
const MENU_BUTTON_HEIGHT = 32;
const MENU_ROW_HEIGHT = 48;
const MENU_ROW_PADDING = (MENU_ROW_HEIGHT - MENU_BUTTON_HEIGHT) / 2;
const MENU_STYLE = `.${MENU_SLOT} > div { padding-top: ${MENU_ROW_PADDING}px !important; padding-bottom: ${MENU_ROW_PADDING}px !important; }
.${MENU_SLOT} > div > :has([role="combobox"]) { max-width: none !important; }
.${MENU_SLOT} [role="combobox"] { padding: ${(MENU_BUTTON_HEIGHT - 20) / 2}px 12px !important; }
.${MENU_SLOT} [role="combobox"] > div > svg { display: none; }
button:has(> .sr-unfolded):not(.gpfocus):not(:hover) { background-image: linear-gradient(#1a9fff, #1a9fff) !important; background-size: 3px 100% !important; background-repeat: no-repeat !important; }`;
const menuValue = (value) => h("span", { style: { display: "flex", alignItems: "center", gap: "6px" } }, value, h(Chevron));
// The default choice is marked in the list that opens, and not on the button,
// which draws the chosen one's own name. The mark's space does not break
// (menu.default): the list's items are flex boxes, which dropped a plain one.
// defaultLabel: what marks it, where that says more than the default (menu.default.*).
function MenuItem({ defaultOption, defaultLabel = "menu.default", ...props }) {
    const options = props.rgOptions.map((option) => option.data === defaultOption
        ? { ...option, label: t(defaultLabel, { label: option.label }) } : option);
    const chosen = props.rgOptions.find((option) => option.data === props.selectedOption);
    return h(DFL.DropdownItem, {
        ...props,
        rgOptions: options,
        renderButtonValue: (value) => menuValue(chosen ? chosen.label : value),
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
function SoundButtons({ sounds, onChange }) {
    return h(DFL.Field, { label: t("sounds"), description: t("sounds.note"), childrenLayout: "below", childrenContainerWidth: "max", bottomSeparator: "standard" }, h("style", null, SOUND_STYLE), h(DFL.Focusable, { "flow-children": "row", style: { display: "flex", gap: "6px" } }, SOUNDS.map((sound) => {
        const on = !!sounds[sound];
        const press = () => onChange(sound, !on);
        return h(DFL.Focusable, {
            key: sound, className: "sr-sound", role: "switch", "aria-checked": on,
            noFocusRing: true, focusable: true, onActivate: press, onClick: press,
            // Pressed anywhere, a Field gives the focus to the one in it that had it
            // last, and keeps the browser from giving it to the one touched.
            onMouseDown: (event) => event.stopPropagation(),
        }, h(LineIcon, { shapes: on ? SOUND_ON : SOUND_OFF, size: 15 }), t(`sounds.${sound}`));
    })));
}
function Row(child) {
    return h(DFL.PanelSectionRow, null, child);
}
// Information that the d-pad can land on: Steam only moves (and scrolls) between
// focusable items, so plain text below the last control could only be reached by
// touch.
function InfoRow(props, ...children) {
    return Row(h(DFL.Field, {
        focusable: true,
        childrenLayout: "below",
        childrenContainerWidth: "max",
        bottomSeparator: "none",
        ...props,
    }, ...children));
}
function App() {
    const [s, setState] = SP_REACT.useState(cachedState);
    const setS = SP_REACT.useCallback((received, at = Date.now()) => {
        const next = withPendingPrefs(received, pendingPrefs);
        // When the backend measured elapsed, so the timer can run on between polls.
        next.received_at = at;
        rememberState(next);
        notifyHeader(next);
        setState(next);
    }, []);
    const [now, setNow] = SP_REACT.useState(Date.now());
    const pinnedTop = SP_REACT.useRef(null);
    const tabRow = SP_REACT.useRef(null);
    // Where the top block rests below the scroller's top edge (under Decky's
    // title), measured once, before anything is pinned.
    const [pinOffset, setPinOffset] = SP_REACT.useState(null);
    // The tabs are pinned under the record card folded (TabRow stickAt), and stuck
    // while they are there and not where they rest.
    const [tabsStuck, setTabsStuck] = SP_REACT.useState(false);
    // The room under the pinned card, which grows as it folds: it ends at the same
    // place in the page whatever the fold.
    const cardRoom = SP_REACT.useRef(null);
    // How far below that room the tabs rest (the error under the card, and the
    // margins), seen while not stuck; null until it has been.
    const tabsGap = SP_REACT.useRef(null);
    // Room under a page too short to fold the card, pin the tabs and fold their names
    // (--sr-page-room on the panel); and where the panel was last scrolled, which a
    // shorter page put in may have cut back before its room is there.
    const pageRoomNow = SP_REACT.useRef(0);
    const scrolledTo = SP_REACT.useRef(0);
    // Where the room under the card ended in the page, which is as low as the card is tall.
    const cardEnd = SP_REACT.useRef(null);
    // When the smooth scroll to where the tabs pin began (pinTabs).
    const pinningSince = SP_REACT.useRef(0);
    // The scroller's scroll-padding-top before the panel first set it, given back as
    // it goes: Decky's plugin list and other plugins' pages scroll in the same box.
    // Kept as the padding is first set (check), not as the scrolling is watched: that
    // runs after the panel has drawn, and so after the padding was set.
    const paddingBefore = SP_REACT.useRef(null);
    const [tab, setTab] = useTab();
    // Mount Again is running; the button stays off until it answers.
    const [remounting, setRemounting] = SP_REACT.useState(false);
    const remount = () => {
        setRemounting(true);
        remountSaveFolder().then(setS).catch(() => { }).finally(() => setRemounting(false));
    };
    const capturing = !!(s && s.capturing);
    SP_REACT.useEffect(() => {
        if (!capturing)
            return undefined;
        const timer = setInterval(() => setNow(Date.now()), TICK_MS);
        return () => clearInterval(timer);
    }, [capturing]);
    // Behind another of the menu's side tabs the panel goes on, and may be built, without a
    // layout: everything is at 0 there, and nothing is to be measured.
    const laidOut = () => !!pinnedTop.current?.offsetHeight;
    const measurePin = () => {
        const element = pinnedTop.current;
        const scroller = findScroller(element, true);
        if (pinOffset !== null || !scroller || !laidOut())
            return;
        const top = element.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
        setPinOffset(Math.max(Math.round(top), 0));
    };
    SP_REACT.useEffect(measurePin);
    const tabsPinned = pinOffset !== null;
    // Where the tabs stay: under the card folded, as far below it as they rest.
    const tabsAt = (pinOffset ?? 0) + RECORD_CARD_FOLDED + TABS_GAP;
    // Rows Steam scrolls into view must not end up under what is pinned: the
    // scroller's scroll-padding-top keeps them below it.
    const check = SP_REACT.useRef(null);
    check.current = () => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller || !tabRow.current || !cardRoom.current || !laidOut())
            return;
        foldRecordCard(pinnedTop.current, scroller.scrollTop);
        // Stuck once they are up where they stay; where they rest they are lower.
        const top = tabRow.current.getBoundingClientRect().top;
        const stuck = top - scroller.getBoundingClientRect().top <= tabsAt + 1;
        if (!stuck)
            tabsGap.current = top - cardRoom.current.getBoundingClientRect().bottom;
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
        if (paddingBefore.current === null)
            paddingBefore.current = scroller.style.scrollPaddingTop;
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
        if (moved && pinning)
            pinTabs(true);
        const start = pinning || (scroller.scrollTop >= at - 1 && scroller.scrollTop < at + PAGE_START);
        scroller.style.overflowAnchor = start ? "none" : "";
    };
    SP_REACT.useEffect(() => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller) {
            setTabsStuck(false);
            foldTabs(tabRow.current, 0);
            return undefined;
        }
        scrolledTo.current = scroller.scrollTop;
        let openedAt = 0; // the opening of the menu this has pinned them for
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
            if (paddingBefore.current !== null)
                scroller.style.scrollPaddingTop = paddingBefore.current;
            paddingBefore.current = null;
            scroller.style.overflowAnchor = "";
        };
    }, [tabsPinned]);
    // Drawn again: the card's notes and what is under it may have changed.
    SP_REACT.useLayoutEffect(() => check.current());
    // Back from another side tab: what was not measured there, before the panel is drawn.
    const onShown = SP_REACT.useRef(null);
    onShown.current = () => {
        measurePin();
        check.current();
    };
    SP_REACT.useEffect(() => {
        const Observer = pinnedTop.current?.ownerDocument?.defaultView?.ResizeObserver;
        if (!Observer)
            return undefined;
        let shown = laidOut();
        const observer = new Observer(() => {
            const now = laidOut();
            if (now && !shown)
                onShown.current();
            shown = now;
        });
        observer.observe(pinnedTop.current);
        return () => observer.disconnect();
    }, [!!s]);
    // Where the panel is scrolled with the tabs just pinned: the start of their page
    // under them. The room under the card ends at the same place in the page.
    const tabsPinnedAt = (scroller) => Math.round(cardRoom.current.getBoundingClientRect().bottom
        - scroller.getBoundingClientRect().top + scroller.scrollTop + (tabsGap.current ?? 0) - tabsAt);
    // unfold: for focus on the tabs, from further down too, back to where their names
    // show (it comes up from the page's first row, a few dozen px). A touch leaves them.
    const pinTabs = (unfold = false) => {
        const scroller = findScroller(pinnedTop.current, true);
        if (!scroller || !cardRoom.current)
            return;
        // Already there or further down, or as far as a short page goes: they show as
        // they are. Steam's smooth scroll there would go on after a touch has put
        // another tab's longer page in, back down to where the short one ends.
        const top = Math.min(tabsPinnedAt(scroller), scroller.scrollHeight - scroller.clientHeight);
        if (unfold ? Math.abs(scroller.scrollTop - top) <= 1 : scroller.scrollTop >= top - 1)
            return;
        pinningSince.current = Date.now();
        scroller.scrollTo({ top, behavior: "smooth" });
    };
    // Another tab: its page from the start, under the tabs pinned. From further
    // down at once; from above, as focus on them scrolls, now that its page is
    // there: the last one may have been too short to reach (the Saved tab).
    const shownTab = SP_REACT.useRef(tab);
    SP_REACT.useLayoutEffect(() => {
        if (shownTab.current === tab)
            return;
        shownTab.current = tab;
        const scroller = findScroller(pinnedTop.current, true);
        if (!tabsPinned || !scroller || !cardRoom.current)
            return;
        // From where it was before the new page came in: a shorter one has cut the
        // scrolling back by now, and has its room only now (check, above).
        const at = tabsPinnedAt(scroller);
        if (scrolledTo.current >= at - 1) {
            // Through Steam's scrollTo, not smooth: that ends the smooth scroll the new
            // tab's focus began as it unfolded them (L1 and R1 focus it first).
            scroller.scrollTo({ top: at, behavior: "instant" });
            check.current();
        }
        else
            pinTabs();
    }, [tab]);
    const refresh = SP_REACT.useCallback(() => getState().then((next) => {
        if (busy(next))
            watchRecording();
        setS(next);
    }).catch(() => { }), [setS]);
    SP_REACT.useEffect(() => {
        refresh();
        const timer = setInterval(refresh, POLL_MS);
        return () => clearInterval(timer);
    }, [refresh]);
    // The backend looks for a new version if it is time to: as often as this may ask.
    SP_REACT.useEffect(() => { checkUpdate(false).then(setS).catch(() => { }); }, []);
    // Note when the panel mounts or shows again, for the record button's guard.
    SP_REACT.useEffect(() => {
        notePanelShown();
        const page = DFL.findSP?.()?.window?.document;
        if (!page)
            return undefined;
        const onVisibility = () => {
            if (page.visibilityState === "visible")
                notePanelShown();
        };
        page.addEventListener("visibilitychange", onVisibility);
        return () => page.removeEventListener("visibilitychange", onVisibility);
    }, []);
    // Built anew after a menu or modal: back to where the panel was scrolled,
    // before it is drawn (layout effects run before the focus effect below).
    SP_REACT.useLayoutEffect(() => {
        const recent = menuOpenId && Date.now() - menuOpenedAt < MENU_RETURN_MS;
        const scroller = findScroller(panelTop);
        if (recent && scroller && menuScrollTop !== null)
            scroller.scrollTop = menuScrollTop;
    }, []);
    // Built anew after a menu or modal: hand focus back to what opened it.
    SP_REACT.useEffect(() => {
        const id = menuOpenId;
        const recent = id && Date.now() - menuOpenedAt < MENU_RETURN_MS;
        forgetMenu();
        // Back from a menu or modal: the opener takes focus and is shown.
        return recent ? focusOnceShown(slotElements[id]) : resetPanelScroll();
    }, []);
    // The last drive went, and its remove button with the focus on it: to the save folder's.
    const drivesMounted = !!s?.drives_mounted;
    const hadDrives = SP_REACT.useRef(false);
    SP_REACT.useEffect(() => {
        if (hadDrives.current && !drivesMounted && tab === "saved" && !panelTop?.ownerDocument?.querySelector(".gpfocus")) {
            takeSteamFocus(slotElements.change ?? slotElements.recordings);
        }
        hadDrives.current = drivesMounted;
    }, [drivesMounted]);
    // So for the replay's button, as the game ends or a recording of its own capture starts: to
    // the record card. Beside one made of the replay it stays.
    const savesReplay = ["on", "starting"].includes(s?.replay?.state);
    const couldSave = SP_REACT.useRef(false);
    SP_REACT.useEffect(() => {
        if (couldSave.current && !savesReplay && !panelTop?.ownerDocument?.querySelector(".gpfocus"))
            takeSteamFocus(slotElements.toggle);
        couldSave.current = savesReplay;
    }, [savesReplay]);
    // Steam's options for screenshots, read each time the panel is drawn, and what is wrong
    // with the folder, looked at as their tab shows and as another folder is set.
    const shots = steamScreenshots();
    const [shotsOpen, setShotsOpen] = SP_REACT.useState(shotsWereOpen);
    const [shotsProblem, setShotsProblem] = SP_REACT.useState("");
    const [, redraw] = SP_REACT.useState(0);
    const shotsShown = !!s && tab === "options";
    SP_REACT.useEffect(() => {
        if (!shotsShown || !shots.folder)
            return undefined;
        let current = true;
        screenshotFolderProblem(shots.folder).then(({ problem }) => { if (current)
            setShotsProblem(problem); }).catch(() => { });
        return () => { current = false; };
    }, [shotsShown, shots.folder]);
    // A new version that was asked for: on to its card, at the top of the page, unless the
    // focus has left the button that asked.
    const [newsAsked, setNewsAsked] = SP_REACT.useState(0);
    SP_REACT.useEffect(() => {
        if (!newsAsked || !slotElements.updateCheck?.querySelector(".gpfocus"))
            return;
        takeSteamFocus(slotElements.update);
        pinTabs(true);
    }, [newsAsked]);
    const asking = SP_REACT.useRef(false); // pressed again meanwhile, GitHub is not asked again
    const askForUpdate = () => {
        if (asking.current)
            return;
        asking.current = true;
        checkUpdate(true).then((next) => {
            setS(next);
            if (next.update.version && !next.update.check_error)
                setNewsAsked((times) => times + 1);
        }).catch(() => { }).finally(() => { asking.current = false; });
    };
    const choose = (call, value) => call(value).then(setS).catch(() => { });
    if (!s) {
        return ScrollPanel(h(DFL.PanelSection, null, TopGroup(Row(h(RecordCard, { title: t("status.loading") })))));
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
    const changeCustomMbps = (value) => saveSlider("custom_mbps", setCustomMbps, value, s, setS);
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
    const hdrChoices = s.hdr_games_choices || ["sdr"];
    const keepsHdr = s.prefs.hdr_games === "hdr";
    const hdrDisplay = capturing && !s.hdr10 && ["external", "external_sdr"].includes(s.hdr);
    const originalNote = t(`original.note.${original}`)
        + (original === "always" && !["plain", "pale.plain"].includes(screen) ? `. ${t(`original.screen.${screen}`)}` : "")
        // It goes on for hours: the screen is not changed for all of them (main.py's CompositeColors).
        + (original === "always" && s.prefs.replay ? `. ${t("original.replay")}` : "");
    const changeHdrPeak = (value) => saveSlider("hdr_peak", setHdrPeak, value, s, setS);
    const toggle = () => {
        if (Date.now() - panelShownAt < RECORD_GUARD_MS)
            return undefined;
        // Before anything else: it answers the press.
        if (!recording && s.prefs.sounds.start)
            playRecordingSound("start");
        watchRecording();
        // The menu goes first, so the recording does not show it closing.
        if (!recording && s.prefs.close_on_start)
            DFL.Navigation?.CloseSideMenus?.();
        return (recording ? stopRecording() : startRecording()).then(setS).catch(() => { });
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
    const lockNote = (mic) => (locked
        ? Row(h(OptionNote, { divider: true, first: true }, h("div", { style: { display: "flex", alignItems: "center", gap: "5px" } }, h(LineIcon, { shapes: BUTTON_ICONS.lock, size: 13 }), t(`locked.${replayLocks ? "replay" : "recording"}${mic ? ".mic" : ""}`)))) : null);
    const kept = s.prefs.replay_seconds;
    // Beside the record card, while there is a game whose last seconds it can save.
    const canSave = savesReplay;
    const saveClip = () => {
        if (Date.now() - panelShownAt < RECORD_GUARD_MS)
            return;
        askReplay().then((next) => { if (next)
            setS(next); });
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
        if (!copies && !folder && !hdr)
            return [];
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
        const button = Row(h(Slot, { id: "shots" }, h(DFL.ButtonItem, {
            layout: "below",
            bottomSeparator: shotsOpen ? "none" : "standard",
            onClick: unfold,
        }, h(DetailLabel, { icon: "shots", news: shotsOpen ? "" : problem, name: t("shots"), open: shotsOpen }, t("shots.note")))));
        if (!shotsOpen)
            return [button];
        const set = (name, value) => setSteamSetting(name, value).then(() => redraw((times) => times + 1)).catch(() => { });
        return [
            button,
            copies ? Row(h(Slot, { id: "shotCopies" }, h(DFL.ToggleField, {
                label: t("shots.copies"),
                description: t("shots.copies.note"),
                bottomSeparator: folder || hdr ? "none" : "standard",
                checked: shots.copies,
                controlled: true,
                onChange: (enabled) => set("save_uncompressed_screenshots", enabled),
            }))) : null,
            folder ? Row(h(Slot, { id: "shotFolder", menu: true }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: hdr ? "none" : "standard",
                // As the save folder's.
                onClick: () => {
                    pickFolder(shots.folder)
                        .finally(() => { if (menuOpenId === "shotFolder")
                        restartMenuReturn(); })
                        .then((chosen) => (chosen ? set("screenshots_path", chosen) : null))
                        .catch(() => { });
                },
            }, h(DetailLabel, { icon: "folder", name: t("shots.folder") }, shots.folder)))) : null,
            problem ? Row(h(Note, { color: WARN_COLOR }, problem)) : null,
            hdr ? Row(h(Slot, { id: "shotHdr", menu: true }, h(MenuItem, {
                label: t("hdr.games"),
                bottomSeparator: "none",
                defaultOption: s.defaults?.hdr_screenshots,
                rgOptions: HDR_SCREENSHOTS.map((data) => ({ data, label: t(`shots.hdr.${data}`) })),
                selectedOption: s.prefs.hdr_screenshots,
                onChange: ({ data }) => setHdrScreenshots(data).then(setS).catch(() => { }),
            }))) : null,
            hdr ? Row(h(OptionNote, { divider: !converts }, t(`shots.hdr.${s.prefs.hdr_screenshots}.note${shots.copies ? ".copies" : ""}`))) : null,
            // Apart from the recordings': also in a game that the replay holds.
            converts ? Row(h(Slot, { id: "shotHighlights" }, h(DFL.ToggleField, {
                label: t("hdr.white"),
                description: t(s.prefs.hdr_screenshots_keep ? "shots.keep.on.note" : "shots.keep.off.note"),
                bottomSeparator: "standard",
                checked: !!s.prefs.hdr_screenshots_keep,
                onChange: (enabled) => setHdrScreenshotsKeep(enabled).then(setS).catch(() => { }),
            }))) : null,
        ];
    };
    // Under the settings, where the button there unfolds them.
    const tools = () => [
        Row(h(Slot, { id: "log", menu: true }, h(DFL.ButtonItem, { layout: "below", bottomSeparator: "none", onClick: openLog }, h(IconLabel, { icon: "log", news: fallback }, t("log"))))),
        Row(h(OptionNote, { divider: true }, t("log.note"))),
        Row(h(DFL.ButtonItem, { layout: "below", bottomSeparator: "none", onClick: showTestPattern }, t("pattern"))),
        Row(h(OptionNote, { divider: true }, t("pattern.note"))),
    ];
    // Last there: the plugin itself. What a look finds shows at the top of the tab.
    const updates = () => [
        Row(h(Slot, { id: "updateCheck" }, h(DFL.ButtonItem, {
            layout: "below",
            bottomSeparator: "none",
            onClick: askForUpdate,
        }, h(DetailLabel, { icon: "update", name: t("update.check"), side: s.update.installed }, updateLine(s.update))))),
        Row(h(Slot, { id: "updateAuto" }, h(DFL.ToggleField, {
            label: t("update.auto"),
            description: t("update.auto.note"),
            bottomSeparator: "none",
            checked: !!s.prefs.update_check,
            onChange: (enabled) => setUpdateCheck(enabled).then(setS).catch(() => { }),
        }))),
        // Changed, it looks at once.
        Row(h(Slot, { id: "updatePre" }, h(DFL.ToggleField, {
            label: t("update.pre"),
            description: t("update.pre.note"),
            bottomSeparator: "none",
            checked: !!s.prefs.update_prereleases,
            onChange: (enabled) => setUpdatePrereleases(enabled).then(setS).catch(() => { }),
        }))),
    ];
    const tabs = {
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
                onChange: (option) => choose(setMethod, option.data),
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
                onChange: (option) => choose(setOriginalColors, option.data),
            }))) : null,
            showOriginal ? Row(h(OptionNote, { divider: true, disabled: locked }, originalNote)) : null,
            // Only where HEVC can be recorded: else there is nothing to choose.
            s.video_codecs.length > 1 ? Row(h(Slot, { id: "videoCodec", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.video_codec,
                label: t("video.codec"),
                bottomSeparator: s.prefs.video_codec === "hevc" ? "none" : "standard",
                disabled: locked,
                rgOptions: s.video_codecs.map((data) => ({ data, label: t(`video.codec.${data}`) })),
                selectedOption: s.prefs.video_codec,
                onChange: (option) => choose(setVideoCodec, option.data),
            }))) : null,
            // H.264 opens anywhere: nothing to tell.
            s.video_codecs.length > 1 && s.prefs.video_codec === "hevc" ? Row(h(OptionNote, { divider: true, disabled: locked }, t("video.note.hevc"))) : null,
            Row(h(Slot, { id: "quality", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.quality,
                label: t("quality"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: qualityOptions,
                selectedOption: s.prefs.quality,
                onChange: (option) => choose(setQuality, option.data),
            }))),
            custom ? Row(h(Slot, { id: "customMbps" }, h(DFL.SliderField, {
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
                rgOptions: s.max_heights.map((data) => ({ data, label: data ? t("height.pixels", { height: data }) : t("height.none") })),
                selectedOption: s.prefs.max_height,
                onChange: (option) => choose(setMaxHeight, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: locked }, t("height.note"))),
            Row(h(Slot, { id: "fps", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.fps,
                label: t("fps"),
                bottomSeparator: "none",
                disabled: locked,
                rgOptions: [60, 30].map((data) => ({ data, label: `${data} FPS` })),
                selectedOption: s.prefs.fps,
                onChange: (option) => choose(setFps, option.data),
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
                onChange: (option) => choose(setHdrGames, option.data),
            }))) : null,
            showHdr && hdrChoices.length > 1 ? Row(h(OptionNote, { divider: true, disabled: locked }, t(`hdr.games.${s.prefs.hdr_games}.note`))) : null,
            showHdr ? Row(h(Slot, { id: "hdrPeak" }, h(DFL.SliderField, {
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
            showHdr && !keepsHdr ? Row(h(Slot, { id: "hdrPaperWhite" }, h(DFL.ToggleField, {
                label: t("hdr.white"),
                description: t(keepHighlights ? "hdr.white.300.note" : "hdr.white.203.note"),
                bottomSeparator: "none",
                disabled: locked,
                checked: keepHighlights,
                onChange: (enabled) => choose(setHdrPaperWhite, enabled ? paperWhiteOn : paperWhiteOff),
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
                rgOptions: s.audio_codecs.map((data) => ({ data, label: t(`audio.codec.${data}`) })),
                selectedOption: s.prefs.audio_codec,
                onChange: (option) => choose(setAudioCodec, option.data),
            }))),
            Row(h(OptionNote, { divider: true, disabled: locked }, t(`audio.note.${s.prefs.audio_codec}`))),
            Row(h(Slot, { id: "audioKbps", menu: true }, h(MenuItem, {
                defaultOption: s.defaults?.audio_kbps,
                label: t("audio.kbps"),
                bottomSeparator: "standard",
                disabled: locked,
                rgOptions: s.audio_kbps_choices.map((data) => ({ data, label: `${data} kbps` })),
                selectedOption: s.prefs.audio_kbps,
                onChange: (option) => choose(setAudioKbps, option.data),
            }))),
            Row(h(Slot, { id: "mic" }, h(DFL.ToggleField, {
                label: t("mic"),
                bottomSeparator: "none",
                disabled: locked && !s.mic_switchable,
                controlled: true, // else it stays drawn on where there is none to turn on
                checked: s.prefs.mic,
                onChange: (enabled) => setMic(enabled).then(setS),
            }))),
            // Shown with the microphone off too, but then they do nothing.
            Row(h(Slot, { id: "micMono" }, h(DFL.ToggleField, {
                label: t("mic.mono"),
                description: t("mic.mono.note"),
                bottomSeparator: "none",
                disabled: locked || !s.prefs.mic,
                checked: s.prefs.mic_mono,
                onChange: (enabled) => setMicMono(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "micMode" }, h(DFL.ToggleField, {
                label: t("mic.separate"),
                bottomSeparator: "none",
                disabled: locked || !s.prefs.mic,
                checked: s.prefs.mic_mode === "separate",
                onChange: (enabled) => setMicMode(enabled ? "separate" : "mix").then(setS),
            }))),
            Row(h(OptionNote, { disabled: locked || !s.prefs.mic }, t(`mic.note.${s.prefs.mic_mode}`))),
        ],
        // All of it shows with the replay off too, to be set first.
        replay: () => (!replay ? [] : [
            Row(h(Slot, { id: "replay" }, h(DFL.ToggleField, {
                label: t("replay"),
                description: t(`replay.${replay.behind ? "behind" : replay.state}`, { length: replayLength(kept) }),
                bottomSeparator: "standard",
                checked: !!s.prefs.replay,
                onChange: (enabled) => setReplay(enabled).then(setS).catch(() => { }),
            }))),
            Row(h(Slot, { id: "replaySeconds" }, h(DFL.SliderField, {
                // Steam's own value is a bare number with a suffix.
                label: h("div", { style: { flex: 1, display: "flex", justifyContent: "space-between" } }, h("span", null, t("replay.length")), h("span", null, replayLength(kept))),
                description: h(LengthMarks, { seconds: replay.seconds, kept }),
                bottomSeparator: "standard",
                // By their place among them: they are not all as far apart.
                value: Math.max(replay.seconds.indexOf(kept), 0),
                min: 0,
                max: replay.seconds.length - 1,
                step: 1,
                onChange: (value) => saveSlider("replay_seconds", setReplaySeconds, replay.seconds[value], s, setS),
            }))),
            // Not locked while the replay runs: it goes on.
            Row(h(Slot, { id: "replayGameOnly" }, h(DFL.ToggleField, {
                label: t("replay.game"),
                description: t(s.prefs.method === "kms" ? "replay.game.note" : "replay.game.note.pw"),
                bottomSeparator: "standard",
                checked: !!s.prefs.replay_game_only,
                onChange: (enabled) => setReplayGameOnly(enabled).then(setS).catch(() => { }),
            }))),
            Row(h(Slot, { id: "replayShortcut" }, h(DFL.ToggleField, {
                label: t("replay.shortcut"),
                description: glyphText(t("replay.shortcut.note")),
                bottomSeparator: "none",
                checked: !!s.prefs.replay_shortcut,
                onChange: (enabled) => setReplayShortcut(enabled).then(setS).catch(() => { }),
            }))),
            Row(h(Slot, { id: "replayButtons", menu: true }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: "standard",
                onClick: () => openShortcut("replay", s, setS),
            }, shortcutGlyphs(s.prefs.replay_shortcut_buttons)))),
            // As the game alone: what is kept stays.
            !achievementsHeard() ? null : Row(h(Slot, { id: "replayAchievements" }, h(DFL.ToggleField, {
                label: t("replay.achievements"),
                description: t("replay.achievements.note"),
                bottomSeparator: "standard",
                checked: !!s.prefs.replay_achievements,
                onChange: (enabled) => setReplayAchievements(enabled).then(setS).catch(() => { }),
            }))),
            Row(h(Slot, { id: "replayStore" }, h(StoreSlider, {
                suits: replay.suits,
                store: s.prefs.replay_store,
                onChange: (store) => saveSlider("replay_store", setReplayStore, store, s, setS),
            }))),
            Row(h(StoreNote, { replay, prefs: s.prefs, recording: !idle })),
        ]),
        options: () => [
            s.update.version ? Row(h(UpdateCard, { key: "update", s })) : null,
            Row(h(Slot, { id: "closeOnStart" }, h(DFL.ToggleField, {
                label: t("close_on_start"),
                bottomSeparator: "standard",
                checked: !!s.prefs.close_on_start,
                onChange: (enabled) => setCloseOnStart(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "sounds" }, h(SoundButtons, {
                sounds: s.prefs.sounds,
                onChange: (sound, enabled) => setSound(sound, enabled).then(setS).catch(() => { }),
            }))),
            Row(h(Slot, { id: "savedToast" }, h(DFL.ToggleField, {
                label: t("saved_toast"),
                description: t("saved_toast.note"),
                bottomSeparator: "standard",
                checked: s.prefs.saved_toast !== false,
                onChange: (enabled) => setSavedToast(enabled).then(setS),
            }))),
            Row(h(Slot, { id: "shortcut" }, h(DFL.ToggleField, {
                label: t("shortcut"),
                description: glyphText(t("shortcut.note")),
                bottomSeparator: "none",
                checked: !!s.prefs.shortcut,
                onChange: (enabled) => setShortcut(enabled).then(setS),
            }))),
            // Also while it is off: the buttons can be chosen first.
            Row(h(Slot, { id: "shortcutButtons", menu: true }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: "standard",
                onClick: () => openShortcut("record", s, setS),
            }, shortcutGlyphs(s.prefs.shortcut_buttons)))),
            ...screenshots(),
            // Always works: what it unfolds is turned off by itself while it cannot be used.
            Row(h(Slot, { id: "tools" }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: s.prefs.tools ? "none" : "standard",
                onClick: () => setTools(!s.prefs.tools).then(setS).catch(() => { }),
            }, h(DetailLabel, { icon: "tools", news: s.prefs.tools ? "" : fallback, name: t("tools"), open: !!s.prefs.tools }, t("tools.note"))))),
            ...(s.prefs.tools ? tools() : []),
            ...updates(),
        ],
        saved: () => [
            // The newest recording in the save folder, also after a restart; opens the player on it.
            s.latest_file ? Row(h(Slot, { key: "last", id: "last" }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: () => openLastRecording(s.latest_file),
            }, h(DetailLabel, { icon: "last", name: t("last") }, recordingName({ name: basename(s.latest_file) }, true))))) : null,
            // A modal hides the menu and the panel is built anew; as a "menu" slot
            // the button gets focus back afterwards, like the dropdowns.
            Row(h(Slot, { key: "recordings", id: "recordings", menu: true }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: openRecordings,
            }, h(DetailLabel, { icon: "recordings", name: t("recordings") }, recordings)))),
            // While it cannot be changed a press does nothing; it looks the same, to be read.
            // The drive choice and the picker are modals too. Browsing can outlast
            // MENU_RETURN_MS, so the return is marked again when they close,
            // keeping the first scroll.
            typeof openFilePicker === "function" ? Row(h(Slot, { key: "change", id: "change", menu: idle }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                onClick: () => {
                    if (!idle)
                        return;
                    pickFolder(s.output_dir)
                        .finally(() => {
                        if (menuOpenId !== "change")
                            return;
                        restartMenuReturn();
                    })
                        .then((chosen) => (chosen ? setOutputDir(chosen).then(setS) : null))
                        .catch(() => { });
                },
            }, h(DetailLabel, { icon: "folder", ...folder }, s.output_dir)))) : InfoRow({ key: "folder" }, h(DetailLabel, folder, s.output_dir)),
            // FAT32 holds no file of 4 GiB: a long recording stops there.
            s.output_fat32 ? Row(h(Note, { key: "fat32", color: WARN_COLOR }, t("folder.fat32"))) : null,
            s.output_dir_custom ? Row(h(DFL.ButtonItem, {
                key: "default",
                layout: "below",
                bottomSeparator: "none",
                disabled: !idle,
                onClick: () => setOutputDir("").then(setS).catch(() => { }),
            }, t("folder.default"))) : null,
            // Any card's or USB drive's, not only the save folder's.
            s.drives_mounted ? Row(h(Slot, { key: "eject", id: "eject", menu: idle && !s.transfer?.running }, h(DFL.ButtonItem, {
                layout: "below",
                bottomSeparator: "none",
                disabled: !idle || !!s.transfer?.running,
                // Writing what is left can outlast MENU_RETURN_MS, as browsing can above.
                onClick: () => openRemoveDrive(() => { if (menuOpenId === "eject")
                    restartMenuReturn(); }),
            }, h(IconLabel, { icon: "eject" }, t("remove"))))) : null,
        ],
    };
    return ScrollPanel(
    // The record card stays pinned at the top of the panel, folding as the rest
    // scrolls under it. A PanelSection's padding, not one: its margin would leave
    // the pinned block, under what the panel sets for the card's fold.
    h("div", { ref: pinnedTop, style: pinOffset !== null ? pinnedTopStyle(pinOffset) : undefined }, h("div", { style: { padding: "0 16px" } }, TopGroup(
    // The card in the same place with the replay's button beside it or not, or it
    // would be another card to Steam, and lose the focus.
    Row(h(DFL.Focusable, { "flow-children": "row", style: { display: "flex", gap: "8px" } }, h("div", { style: { flex: 1, minWidth: 0 } }, h(Slot, { id: "toggle" }, h(RecordCard, {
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
    s.error ? h("div", { style: { marginTop: `${-CARD_ROOM}px` } }, h(DFL.PanelSection, null, ScrollGroup(
    // Apart from the card above it as the card is from the title.
    Row(h("div", { className: "sr-error", style: { paddingTop: "8px" } }, h(Note, { color: [...SAVED_NOTES, "replay_elsewhere"].includes(s.error) ? WARN_COLOR : ERROR_COLOR }, t(`err.${s.error}`) + (s.error_detail ? ` (${s.error_detail})` : "")))), DRIVE_ERRORS.includes(s.error) && idle && s.output_removable ? Row(h(DFL.ButtonItem, { layout: "below", bottomSeparator: "none", disabled: remounting, onClick: remount }, t("remount"))) : null, Row(h(DFL.ButtonItem, { layout: "below", bottomSeparator: "none", onClick: () => clearError().then(setS) }, t("dismiss")))))) : null, h(TabRow, { tab, onTab: setTab, news: { options: fallback ? { label: fallback } : s.update.version ? { label: t("update.new", { version: s.update.version }), color: NEW_COLOR } : null }, stickAt: tabsPinned ? tabsAt : null, stuck: tabsStuck, cover: TABS_GAP, rowRef: tabRow, pin: () => pinTabs(true) }), 
    // A row touched shows the tabs pinned over its page, as a row reached from them does.
    h(TabPage, { tab, onTap: tabsPinned ? () => pinTabs() : undefined }, h("style", null, MENU_STYLE), h(DFL.PanelSection, null, ScrollGroup(...tabs[tab]()))), 
    // Empty but on short pages: the Saved tab's.
    h("div", { className: "sr-page-room", style: { height: "var(--sr-page-room, 0px)" } }));
}

// Layer 8: what starts and stops with the plugin. A module imports only from lower
// layers (the number at the top of each), which tests/js/imports.test.mjs keeps.
var index = definePlugin(() => {
    // Heard by the plugin, not the panel: toasts come with the menu closed too.
    const stopListening = listenState(stateTold);
    // One look at load sets what counts as new, then watch only if something runs.
    checkRecording().then((s) => {
        if (s && busy(s))
            watchRecording();
    });
    watchDisplaySettings();
    loadRecordingSounds();
    tidyViewers(true);
    // The backend adds its own of an HDR game's, in Steam's folder and by Steam's name.
    const stopScreenshots = watchScreenshots(() => { screenshotStarted(steamScreenshots().folder).catch(() => { }); }, (name) => { screenshotWritten(steamScreenshots().folder, name).catch(() => { }); });
    // Always: whether a replay is saved of it is the backend's to say.
    const stopAchievements = watchAchievements(() => { achievementReached().catch(() => { }); });
    const removeHeaderIcon = addHeaderIcon(h(HeaderIcon, { key: "screen-recorder" }));
    return {
        name: {"name":"Screen Recorder"}.name,
        content: h(App, null),
        icon: h(PluginListIcon, null),
        onDismount() {
            stopListening();
            stopWatching();
            stopScreenshots();
            stopAchievements();
            removeHeaderIcon();
            notifyHeader(null); // gone from the header before that is drawn again
            holdMenuBlur(false);
            freeSystemButtons();
            unwatchDisplaySettings();
            removeViewers();
            closePluginPage({"name":"Screen Recorder"}.name);
        },
    };
});

export { index as default };
//# sourceMappingURL=index.js.map
