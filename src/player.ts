// Layer 6: the player, the delete confirmation, and copying or moving recordings.

import { openFilePicker, toaster } from "@decky/api";
import { DialogButton, Focusable, GamepadButton, ModalRoot, showModal, staticClasses } from "@decky/ui";
import { createPortal } from "react-dom";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { cancelTransfer, deleteRecording, getState, listDrives, listRecordings, listenState, mountDrive, removableDrives, removeDrive, transferRecordings, viewerUsable } from "./backend";
import { GuardedConfirmModal, guardOpenEcho, markModalShown } from "./focus";
import { SEEK_SECONDS, fittingSize, indexAfterDelete, pixelExactBox, skipPast, transferLine, trimTime, videoLabel } from "./pure";
import type { Skip } from "./pure";
import { ButtonGlyph, ERROR_COLOR, FOLDER_PICKER, HdrBadge, LineIcon, MODAL_TITLE, NOTE, WARN_COLOR, h, recordingName, t } from "./shared";
import { fitFilePicker, fitPlayerDialog, narrowDialog } from "./steam-internals";
import { TRIM_BAR_HEIGHT, TrimBar, TrimKeys, trimLength, useTrim } from "./trim";

// Recording list and player. The backend serves the files on 127.0.0.1 (Steam's
// pages cannot open local files); Steam's browser engine plays the H.264/AAC MP4s.
// HTMLMediaElement's MediaError.MEDIA_ERR_DECODE.
const MEDIA_ERR_DECODE = 3;

// Asks first; resolves with the remaining items once the file is gone.
export function confirmDelete(item: any, onDeleted: (items: any) => void) {
    guardOpenEcho();
    showModal(h(GuardedConfirmModal, {
        strTitle: t("delete.title"),
        strDescription: t("delete.body", { name: item.name }),
        strOKButtonText: t("delete"),
        onOK: () => deleteRecording(item.name).then((result: any) => onDeleted(result?.items)).catch(() => {}),
    }));
}

// Asks before the part chosen of a recording is saved: as another file, not in its place.
function confirmTrim(trim: any, save: () => void) {
    guardOpenEcho();
    showModal(h(GuardedConfirmModal, {
        strTitle: t("trim.save.title"),
        strDescription: h("div", null,
            h("div", { style: { fontVariantNumeric: "tabular-nums" } }, `${trimTime(trim.start)} – ${trimTime(trim.end)} (${trimLength(trim)})`),
            h("div", null, t("trim.save.body"))),
        strOKButtonText: t("trim.save"),
        onOK: save,
    }));
}

const FSTYPE_NAMES: Record<string, string> = { exfat: "exFAT", vfat: "FAT32", ntfs: "NTFS", ntfs3: "NTFS" };
const gb = (bytes: number) => (bytes / 1024 ** 3).toFixed(1);

// The drives to pick a folder on: the internal one, then each microSD card or
// USB drive, whose top is hard to find by browsing from the home folder. Game
// mode mounts only ext4 ones; the others (exFAT and the like) are mounted here
// when picked.
const DRIVES_WIDTH = 500;

// The internal drive as a disk, a microSD card as a card with a cut corner, a USB
// drive as a stick.
const DRIVE_ICONS: Record<string, any[]> = {
    internal: [["rect", { x: 3, y: 5, width: 18, height: 14, rx: 2.5 }], ["path", { d: "M3 13.5h18" }],
        ["circle", { cx: 17, cy: 16.3, r: 1.2, fill: "currentColor", stroke: "none" }]],
    sd: [["path", { d: "M9 2.5h8.5a2 2 0 0 1 2 2v15a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2V7z" }], ["path", { d: "M10 6.5v3M13 6.5v3M16 6.5v3" }]],
    usb: [["rect", { x: 6.5, y: 9, width: 11, height: 12.5, rx: 2 }], ["path", { d: "M8.5 9V3h7v6M10.5 5.5v1M13.5 5.5v1" }]],
};

// A drive as a button: its icon and what it is at the left, cut short where long,
// side at the right.
function DriveButton({ drive, side, disabled, onClick }: any) {
    return h(DialogButton, {
        style: { display: "flex", alignItems: "center", gap: "10px", marginBottom: "8px" },
        disabled,
        onClick,
    }, h(LineIcon, { shapes: DRIVE_ICONS[drive.kind || "internal"] ?? DRIVE_ICONS.internal }),
        h("span", { style: { flex: "1 1 auto", minWidth: 0, textAlign: "left", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } },
            drive.kind ? `${t(`drive.${drive.kind}`)} · ${drive.name}` : t("drive.internal")),
        side ? h("span", { style: { color: "#8b929a", flexShrink: 0, whiteSpace: "nowrap" } }, side) : null);
}

const freeSpace = (bytes: any) => (bytes !== null && bytes !== undefined ? t("free", { gb: gb(bytes) }) : "");

function DriveModal({ drives, onPick, closeModal }: any) {
    useEffect(markModalShown, []);
    const title = useRef<any>(null);
    useLayoutEffect(() => narrowDialog(title.current, DRIVES_WIDTH), []);
    const [mounting, setMounting] = useState("");
    const [notice, setNotice] = useState("");
    const choose = (start: string) => {
        onPick(start);
        closeModal?.();
    };
    const mount = (drive: any) => {
        if (mounting) return;
        setMounting(drive.device);
        setNotice("");
        mountDrive(drive.device).then((result: any) => {
            if (result?.path) choose(result.path);
            else setNotice(t("drive.mount_failed"));
        }).catch(() => setNotice(t("drive.mount_failed"))).finally(() => setMounting(""));
    };
    const button = (drive: any, side: string, onClick: () => void) => h(DriveButton, { drive, side, disabled: !!mounting, onClick });
    const unmounted = drives.unmounted ?? [];
    return h(ModalRoot, { closeModal },
        h("div", { ref: title, className: staticClasses.Title, style: MODAL_TITLE }, t("drive.title")),
        h(Focusable, { "flow-children": "column" },
            button({}, freeSpace(drives.internal?.free), () => choose(drives.internal?.start)),
            ...(drives.drives ?? []).map((drive: any) => button(drive, freeSpace(drive.free), () => choose(drive.start))),
            ...unmounted.map((drive: any) =>
                button(drive,
                    mounting === drive.device ? t("drive.mounting") : t("drive.unmounted", { fstype: FSTYPE_NAMES[drive.fstype] ?? String(drive.fstype).toUpperCase() }),
                    () => mount(drive)))),
        notice ? h("div", { style: { ...NOTE, color: ERROR_COLOR } }, notice)
        : drives.drives?.length || unmounted.length ? null : h("div", { style: NOTE }, t("drive.none")));
}

// Asks for the drive, then opens Decky's folder picker on it: on the last folder
// when that is on the drive, else at its top. Resolves with the folder, or null
// when either was closed.
export function pickFolder(start: string): Promise<string | null> {
    if (!openFilePicker) return Promise.resolve(null);
    return listDrives(start).then((drives: any) => new Promise<string | null>((resolve) => {
        let picked = false;
        guardOpenEcho();
        showModal(h(DriveModal, {
            drives,
            onPick: (from: string) => {
                picked = true;
                guardOpenEcho();
                fitFilePicker(openFilePicker(FOLDER_PICKER, from, false, true))
                    .then((result: any) => resolve(result?.realpath || result?.path || null))
                    .catch(() => resolve(null));
            },
        }), undefined, { fnOnClose: () => { if (!picked) resolve(null); } });
    })).catch(() => null);
}

// Safely removing a card or USB drive: pressing it here does, so a drive is always
// named before it goes. Closed meanwhile, a toast tells how it ended.
function RemoveModal({ drives, closeModal }: any) {
    useEffect(markModalShown, []);
    const title = useRef<any>(null);
    useLayoutEffect(() => narrowDialog(title.current, DRIVES_WIDTH), []);
    const shown = useRef(true);
    useEffect(() => () => { shown.current = false; }, []);
    const [removing, setRemoving] = useState("");
    const [removed, setRemoved] = useState("");
    const [error, setError] = useState("");
    const remove = (drive: any) => {
        if (removing) return;
        setRemoving(drive.disk);
        setError("");
        removeDrive(drive.disk).then((result: any) => result?.error ?? "", () => "failed").then((code: string) => {
            const name = drive.name;
            if (!shown.current) {
                toaster?.toast?.({ title: t("remove"), body: t(code ? "remove.failed" : "remove.done", { name }) });
            } else if (code) {
                setRemoving("");
                setError(t(`remove.err.${code}`, { name }));
            } else {
                setRemoving("");
                setRemoved(name);
            }
        });
    };
    const note = (color: string | undefined, text: string) => h("div", { style: color ? { ...NOTE, color } : NOTE }, text);
    const games = drives.filter((drive: any) => drive.games);
    return h(ModalRoot, { closeModal },
        h("div", { ref: title, className: staticClasses.Title, style: MODAL_TITLE }, t("remove")),
        removed ? h(Focusable, { key: "removed", "flow-children": "column" },
            h("div", { style: { margin: "4px 0 16px" } }, t("remove.done", { name: removed })),
            h(DialogButton, { autoFocus: true, onClick: () => closeModal?.() }, t("ok")))
        : h(Focusable, { key: "drives", "flow-children": "column" },
            h("div", { style: { ...NOTE, marginBottom: "8px" } }, t(removing ? "remove.wait" : "remove.body")),
            ...drives.map((drive: any) => h(DriveButton, {
                key: drive.disk, drive, disabled: !!removing,
                side: removing === drive.disk ? t("remove.removing") : freeSpace(drive.free),
                onClick: () => remove(drive),
            })),
            ...games.map((drive: any) => note(WARN_COLOR, t("remove.games", { name: drive.name }))),
            error ? note(ERROR_COLOR, error) : null,
            drives.length ? null : note(undefined, t("drive.none"))));
}

// Resolves once the drives are listed and the modal is up; onClose as it closes.
export function openRemoveDrive(onClose: () => void): Promise<void> {
    return removableDrives().then((drives: any) => {
        guardOpenEcho();
        showModal(h(RemoveModal, { drives: drives ?? [] }), undefined, { fnOnClose: onClose });
    }).catch(() => {});
}

// Picks a folder and copies or moves names there in the background, showing
// its progress. Resolves with the job's id and "" when it started, why it did
// not, or null when no folder was picked.
export function chooseTransfer(names: string[], mode: "copy" | "move", start: string): Promise<{ error: string; id?: number } | null> {
    if (!names.length) return Promise.resolve(null);
    return pickFolder(start).then((folder) => {
        if (!folder) return null;
        return transferRecordings(names, folder, mode).then((result: any) => {
            const error = result?.error ?? "";
            if (!error) {
                guardOpenEcho();
                showModal(h(TransferModal, null));
            }
            return { error, id: result?.id ?? undefined };
        });
    }).catch(() => null);
}

// The running copy or move, then how it ended. B or Close leaves it running in
// the background, where the panel's status card still shows it.
function TransferModal({ closeModal }: any) {
    useEffect(markModalShown, []);
    const state = useTransferState();
    const job = state?.transfer;
    if (!job) return h(ModalRoot, { closeModal }, h("div", { style: NOTE }, t("status.loading")));
    const line = transferLine(job);
    const percent = job.running ? job.percent : (job.cancelled || job.failed ? job.percent : 100);
    const title = job.running ? t(`transfer.${job.mode}.title`)
        : job.failed ? t("transfer.failed") : job.cancelled ? t(`transfer.${job.mode}.cancelled`) : t(`transfer.${job.mode}.done`);
    const detail = job.running ? t(line!.key, line!.values)
        : job.failed ? t("transfer.failed.count", { failed: job.failed, total: job.total })
        : t("transfer.count", { done: job.done, total: job.total });
    return h(ModalRoot, { closeModal },
        h("div", { className: staticClasses.Title, style: MODAL_TITLE }, title),
        h("div", { style: { ...NOTE, fontVariantNumeric: "tabular-nums", color: job.failed && !job.running ? ERROR_COLOR : NOTE.color } }, detail),
        h("div", { style: { height: "8px", borderRadius: "4px", background: "#3d4450", overflow: "hidden", margin: "10px 0" } },
            h("div", { style: { height: "100%", width: `${percent}%`, background: "#1a9fff" } })),
        h("div", { style: { ...NOTE, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, t("transfer.folder", { folder: job.folder })),
        h(Focusable, { "flow-children": "row", style: { display: "flex", justifyContent: "flex-end", gap: "8px", marginTop: "16px" } },
            job.running ? h(DialogButton, { style: PLAYER_BUTTON, onClick: () => { cancelTransfer().catch(() => {}); } }, t("transfer.cancel")) : null,
            h(DialogButton, { style: PLAYER_BUTTON, onClick: () => closeModal?.() }, job.running ? t("transfer.hide") : t("ok"))));
}

// Watch in HDR, trim, copy, move or delete the recording the player shows: a screen, brackets
// around a play sign, copy as two sheets, move as an arrow into a folder, delete as a bin.
const OPTIONS_WIDTH = 280;
const OPTION_ICONS: Record<string, any[]> = {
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
    return h("svg", { viewBox: "0 0 54 36", width: 36, height: 24, style: { display: "block", background: "#3d4450", borderRadius: "4px" } },
        ...[9, 16, 23].map((y) => h("rect", { x: 17, y, width: 20, height: 3, rx: 1.5, fill: "#ffffff" })));
}

function OptionsModal({ onChoose, canWatch, canDelete, busy, closeModal }: any) {
    useEffect(markModalShown, []);
    const title = useRef<any>(null);
    useLayoutEffect(() => narrowDialog(title.current, OPTIONS_WIDTH), []);
    const choose = (action: string) => {
        closeModal?.();
        onChoose(action);
    };
    const button = (action: string, disabled = false) => h(DialogButton, {
        style: { marginBottom: "8px" }, disabled, onClick: () => choose(action),
    }, h("div", { style: ICON_LABEL }, h(LineIcon, { shapes: OPTION_ICONS[action] }), h("span", null, t(action))));
    return h(ModalRoot, { closeModal },
        h("div", { ref: title, className: staticClasses.Title, style: MODAL_TITLE }, t("options")),
        h(Focusable, { "flow-children": "column" },
            canWatch ? button("watch_hdr") : null, button("trim", busy), h("div", { style: OPTIONS_LINE }), button("copy", busy), button("move", busy), canDelete ? button("delete") : null),
        busy ? h("div", { style: NOTE }, t("transfer.busy")) : null);
}

// With state events the job's progress comes twice a second; without them, or
// when they stop, it is asked for this often while the job runs.
const TRANSFER_ASK_MS = 1000;

// The backend's state while a modal is open, for the copy or move job: told by
// events, asked for while a job runs and no event came for a while.
export function useTransferState() {
    const [state, setState] = useState<any>(null);
    const running = useRef(false);
    useEffect(() => {
        let alive = true;
        let seq = -1;
        let toldAt = 0;
        const take = (next: any) => {
            if (!alive || !next || next.seq < seq) return;
            seq = next.seq ?? seq;
            running.current = !!next.transfer?.running;
            // Events carry less than an answer; what they leave out is kept.
            setState((last: any) => ({ ...last, ...next }));
        };
        const ask = () => getState().then(take).catch(() => {});
        ask();
        const stop = listenState((next: any) => { toldAt = Date.now(); take(next); });
        const timer = setInterval(() => {
            if (running.current && Date.now() - toldAt >= TRANSFER_ASK_MS) ask();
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
const PLAYER_KEYS: [string[], string][] = [
    [["a"], "player.play"], [["left", "right"], "player.seek"], [["l1", "r1"], "player.step"],
    [["y"], "player.fullscreen"], [["b"], "player.back"],
];

function PlayerKeys() {
    return h("div", { style: { display: "flex", alignItems: "center", flexWrap: "wrap", columnGap: "14px", rowGap: "2px" } },
        ...PLAYER_KEYS.map(([names, key]) => h("span", { key, style: { display: "inline-flex", alignItems: "center", gap: "4px", whiteSpace: "nowrap" } },
            ...names.map((name) => h(ButtonGlyph, { key: name, name, height: 18 })), h("span", null, t(key)))));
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
export function PlayerModal({ items: given, index: startIndex, baseUrl, infos: shared = {}, onDelete, onWatch, closeModal }: any) {
    useEffect(markModalShown, []);
    const video = useRef<any>(null);
    const holder = useRef<any>(null);
    const slot = useRef<any>(null);
    const trimBar = useRef<any>(null);
    const fullSlot = useRef<any>(null);
    // One video element for both the modal and the full window: it lives in this
    // box, and the box moves between the two. A new element for each place had to
    // load the file again, which showed black frames on every Y.
    const [box, setBox] = useState<any>(null);
    // The recording whose picture is on screen. After L1/R1 the last one stays on
    // top, paused, until the next one has its first frame, instead of black.
    const [shown, setShown] = useState<any>(null);
    const [items, setItems] = useState<any[]>(given);
    const [index, setIndex] = useState(startIndex);
    const [failed, setFailed] = useState(false);
    // Damaged parts skipped in this recording (skipPast), and the last skip.
    const [skipped, setSkipped] = useState(false);
    const lastSkip = useRef<Skip | null>(null);
    const [full, setFull] = useState(false);
    // Tallest video box that keeps the dialog between Steam's top and bottom bars.
    const [boxMax, setBoxMax] = useState<any>(null);
    // Each recording's own size, once its metadata is in (for the full screen).
    const [sizes, setSizes] = useState<Record<string, [number, number]>>({});
    const item = items[index];
    const url = baseUrl + encodeURIComponent(item.name);
    // Size and frame rate after the title: what the list's cards already read, and
    // this one's and its neighbours' fetched ahead, so they come with the title on
    // L1/R1 instead of a moment after it.
    const [infos, setInfos] = useState<Record<string, any>>(() => ({ ...shared }));
    useEffect(() => {
        for (const near of [index, index - 1, index + 1]) {
            const name = items[near]?.name;
            if (!name || name in infos) continue;
            fetch(`${baseUrl}meta/${encodeURIComponent(name)}`).then((r) => r.json())
                .then((info) => {
                    shared[name] = info;
                    setInfos((known: any) => ({ ...known, [name]: info }));
                }).catch(() => {});
        }
    }, [index, items]);
    // The date in the title's size; the method goes with the size and frame rate.
    const [date, ...made] = recordingName(item).split(" · ");
    const step = (by: number) => {
        const next = index + by;
        if (next < 0 || next >= items.length) return;
        setFailed(false);
        setSkipped(false);
        setNotice("");
        lastSkip.current = null;
        video.current?.pause();
        setIndex(next);
    };
    const toggle = () => {
        const element = video.current;
        if (!element) return;
        if (element.paused) element.play().catch(() => {});
        else element.pause();
    };
    const seek = (seconds: number) => {
        const element = video.current;
        if (!element || !Number.isFinite(element.duration)) return;
        element.currentTime = Math.min(Math.max(element.currentTime + seconds, 0), element.duration);
    };
    const onDirection = (event: any) => {
        const button = event?.detail?.button;
        if (button === GamepadButton.DIR_LEFT) seek(-SEEK_SECONDS);
        else if (button === GamepadButton.DIR_RIGHT) seek(SEEK_SECONDS);
        // Full screen: up and down go nowhere, so focus cannot slip to Delete.
        else if (!full) return false;
        return true;
    };
    const onButtonDown = (event: any) => {
        const button = event?.detail?.button;
        if (button === GamepadButton.BUMPER_LEFT) step(-1);
        else if (button === GamepadButton.BUMPER_RIGHT) step(1);
    };
    // Y: the browser's fullscreen needs a real user gesture and refuses Steam's
    // button events, so the player covers the whole Steam window instead.
    const toggleFull = () => setFull((value: boolean) => !value);
    const onCancel = (event: any) => {
        if (!full) return false;
        event?.stopPropagation?.();
        toggleFull();
        return true;
    };
    const frameReady = () => setShown(url);
    const onVideoError = (event: any) => {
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
            if (trim && !trim.playing) element.pause();
            else element.play().catch(() => {});
        }, { once: true });
        element.load();
    };
    const page = holder.current?.ownerDocument;
    const view = page?.defaultView;
    // Full screen draws a video that fits one pixel to one (pixelExactBox);
    // otherwise, and before its size is known, it fills the box.
    const placeVideo = (src: string) => {
        const size = sizes[src];
        const exact = full && size && view
            ? pixelExactBox(size[0], size[1], view.innerWidth, view.innerHeight, view.devicePixelRatio) : null;
        return exact
            ? { position: "absolute", left: `${exact.left}px`, top: `${exact.top}px`, width: `${exact.width}px`, height: `${exact.height}px`, objectFit: "fill" }
            : { width: "100%", height: "100%", objectFit: "contain" };
    };
    const sizeKnown = (event: any) => {
        const { videoWidth, videoHeight } = event?.target || {};
        if (videoWidth > 0 && videoHeight > 0) setSizes((known: any) => ({ ...known, [url]: [videoWidth, videoHeight] }));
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
        if (!onDelete) return;
        onDelete(item, () => {
            const left = items.filter((other: any) => other.name !== item.name);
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
    const [usable, setUsable] = useState<boolean | null>(null);
    useEffect(() => {
        if (isHdr && onWatch) viewerUsable().then((can: any) => setUsable(can === true)).catch(() => setUsable(false));
    }, [isHdr]);
    const canWatch = isHdr && !!usable && !!onWatch;
    const transferState = useTransferState();
    const transfer = transferState?.transfer;
    // The part cut out of it, once it is saved, in the list as it is then.
    const showCut = (name: string) => listRecordings().then((data: any) => {
        const found = data?.items?.findIndex((other: any) => other.name === name) ?? -1;
        if (found < 0) return;
        setFailed(false);
        setSkipped(false);
        setNotice("");
        lastSkip.current = null;
        setItems(data.items);
        setIndex(found);
    });
    const { trim, begin, props: trimming, seekOn, press, head, percent } = useTrim(video, holder, transfer, confirmTrim, showCut);
    // As it is now, for what comes later than the drawing it was asked for in.
    const latest = useRef<any>(null);
    latest.current = { name: item.name, full, trim };
    // HDR is told by the badge under the video, and here only where there is none.
    const infoText = [...made, videoLabel({ ...infos[item.name], hdr: isHdr && (!onWatch || usable === false) })].filter(Boolean).join(" · ");
    const titleLine = useRef<any>(null);
    const infoPart = useRef<any>(null);
    useLayoutEffect(() => {
        const line = titleLine.current, info = infoPart.current;
        if (!line || !info) return;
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
    const [notice, setNotice] = useState("");
    const [movingJob, setMovingJob] = useState<any>(null);
    const options = () => {
        if (full) return;
        guardOpenEcho();
        showModal(h(OptionsModal, {
            canWatch,
            canDelete: !!onDelete,
            busy: !!transfer?.running,
            onChoose: (action: string) => (action === "watch_hdr" ? watch() : action === "trim" ? startTrim() : action === "delete" ? remove() : startTransfer(action as "copy" | "move")),
        }));
    };
    const startTrim = () => {
        setNotice("");
        begin(item, () => latest.current.name === item.name && !latest.current.full).then((problem) => problem && setNotice(t(problem)));
    };
    const startTransfer = (mode: "copy" | "move") => {
        setNotice("");
        chooseTransfer([item.name], mode, transferState?.transfer_start || transferState?.output_dir || "").then((started) => {
            if (started?.error) setNotice(t(`err.${started.error}`));
            else if (started && mode === "move" && started.id !== undefined) setMovingJob(started.id);
        });
    };
    useEffect(() => {
        if (movingJob === null || !transfer || transfer.id !== movingJob || transfer.running) return;
        setMovingJob(null);
        if (transfer.done) closeModal?.();
    }, [movingJob, transfer?.id, transfer?.running]);
    // The video box gets what the rest of the dialog leaves between Steam's bars.
    // One pixel spare: offset sizes are whole pixels, and the title line is not
    // (35.33 px with its 20 and 16 px text), so the dialog ran a fraction of a pixel
    // past the scroller, which then moved it on each focus change and touch drag.
    useLayoutEffect(() => {
        const show = (box: number) => { if (box > 0) setBoxMax(box); };
        const fit = fitPlayerDialog(holder.current, (dialog: any) => dialog.offsetHeight - slot.current.offsetHeight - (trimBar.current?.offsetHeight ?? 0) + 1, show);
        show(fit?.box ?? 0);
        return fit?.restore;
    }, []);
    useLayoutEffect(() => {
        const element = holder.current.ownerDocument.createElement("div");
        element.style.width = "100%";
        element.style.height = "100%";
        element.style.position = "relative";
        setBox(element);
    }, []);
    // Moved in one step (appendChild), so the video keeps playing: the browser
    // pauses a media element only when it is still out of the page afterwards.
    useLayoutEffect(() => {
        const target = full ? fullSlot.current : slot.current;
        if (box && target && box.parentNode !== target) target.appendChild(box);
    }, [box, full, page]);
    // Stop loading when the modal goes away. A layout cleanup runs before React
    // takes the videos out of the box (and clears the video ref); a plain
    // effect's cleanup would find neither.
    useLayoutEffect(() => () => {
        box?.querySelectorAll("video").forEach((element: any) => {
            element.pause();
            element.removeAttribute("src");
            element.load();
        });
    }, [box]);
    // A picture that is pressed itself, as Steam's badge: no button around it, but room for a
    // finger, beyond the row's ends too, and what is above and below it.
    const mark = (label: string, press: () => void, picture: any) => h(Focusable, {
        className: `sr-mark sr-mark-${label}`, role: "button", "aria-label": t(label), noFocusRing: true,
        style: { padding: "8px", margin: "-8px", cursor: "pointer" },
        onActivate: press, onClick: press, onOKActionDescription: t(label),
        // L1 and R1 step from here too, as from the video.
        onButtonDown,
    }, picture);
    return h(ModalRoot, { closeModal },
        // One line on Deck's screen: Steam's Title class is 22 px, and at that size the
        // date, method, size, frame rate and counter (606 px) did not fit its 573 px.
        // Longer ones get smaller, and end in an ellipsis where that is not enough. No line
        // height of their own: smaller, they made the line higher and the video less so.
        h("div", { className: staticClasses.Title, style: { ...MODAL_TITLE, paddingTop: 0, marginBottom: "6px", display: "flex", alignItems: "center", gap: "12px", fontSize: "20px" } },
            h("span", { ref: titleLine, style: { flex: "1 1 auto", minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, trim ? t("trim") : date,
                trim ? h("span", { style: { color: "#8b929a", fontSize: `${INFO_SIZE}px`, lineHeight: 0, ...(trim.error ? { color: ERROR_COLOR } : null) } }, ` · ${trim.error ? t(trim.error) : date}`)
                : infoText ? h("span", { ref: infoPart, style: { color: "#8b929a", fontSize: `${INFO_SIZE}px`, lineHeight: 0 } }, ` · ${infoText}`) : null),
            h("span", { style: { color: "#8b929a", flex: "0 0 auto", fontVariantNumeric: "tabular-nums" } },
                trim ? trimLength(trim) : `${index + 1} / ${items.length}`)),
        h(Focusable, trim ? { ...trimming, noFocusRing: true } : {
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
            } }))),
        box ? createPortal(renderVideo(), box) : null,
        // Kept in the page and only hidden, so the box never leaves the document.
        page ? createPortal(h("div", {
            ref: fullSlot,
            style: { position: "fixed", inset: 0, zIndex: 10000, background: "#000", display: full ? "block" : "none" },
        }), page.body) : null,
        trim ? h("div", { ref: trimBar }, h(TrimBar, { trim, put: press.put, head })) : null,
        h("div", { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", minHeight: "24px", marginTop: "8px" } },
            trim ? h("div", { style: NOTE }, h(TrimKeys, { trim, press, percent })) : h("div", { style: notice ? { ...NOTE, color: ERROR_COLOR } : NOTE },
                notice || (failed || skipped ? t(failed ? "player.error" : "player.skipped") : h(PlayerKeys))),
            // Hidden but kept while full: removing it shortened the modal, which
            // moved the video up and down while Steam's focus ring stayed where it
            // was. Up and down are blocked while full, so focus cannot reach it.
            // While a part is chosen its keys take that room: in Korean they filled all but
            // 6 px of what an HDR recording's two marks left (2026-12-31).
            h(Focusable, { "flow-children": "row", style: { display: trim ? "none" : "flex", alignItems: "center", gap: "16px", flex: "0 0 auto", visibility: full ? "hidden" : "visible" } },
                h("style", null, MARK_STYLE),
                canWatch ? mark("watch_hdr", watch, h(HdrBadge)) : null,
                // The sign alone: with "Options" beside it, the hint wrapped onto a second
                // line in English.
                mark("options", options, h(MenuBadge)))));
}
