// Layer 6: the player and the delete confirmation.

import { DialogButton, Focusable, GamepadButton, ModalRoot, showModal, staticClasses } from "@decky/ui";
import { createPortal } from "react-dom";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { deleteRecording } from "./backend";
import { GuardedConfirmModal, guardOpenEcho, markModalShown } from "./focus";
import { pixelExactBox, recordingLabel, videoLabel } from "./pure";
import { MODAL_TITLE, NOTE, h, t } from "./shared";
import { fitPlayerDialog } from "./steam-internals";

// Recording list and player. The backend serves the files on 127.0.0.1 (Steam's
// pages cannot open local files); Steam's browser engine plays the H.264/AAC MP4s.
const SEEK_SECONDS = 5;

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

// Height the player's title, hint/delete row, dialog padding and Steam's bars
// take from the screen, measured on Deck (534 px tall). Only until the player
// has measured what it really has: at 1500x844 it was 235.
const PLAYER_CHROME = 222;

// Plays items[index]; L1 and R1 step to the previous and next recording in the
// album's order (newest first), stopping at either end.
export function PlayerModal({ items, index: startIndex, baseUrl, infos: shared = {}, onDelete, closeModal }: any) {
    useEffect(markModalShown, []);
    const video = useRef<any>(null);
    const holder = useRef<any>(null);
    const slot = useRef<any>(null);
    const fullSlot = useRef<any>(null);
    // One video element for both the modal and the full window: it lives in this
    // box, and the box moves between the two. A new element for each place had to
    // load the file again, which showed black frames on every Y.
    const [box, setBox] = useState<any>(null);
    // The recording whose picture is on screen. After L1/R1 the last one stays on
    // top, paused, until the next one has its first frame, instead of black.
    const [shown, setShown] = useState<any>(null);
    const [index, setIndex] = useState(startIndex);
    const [failed, setFailed] = useState(false);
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
    }, [index]);
    // The date in the title's size; the method goes with the size and frame rate.
    const [date, method] = recordingLabel(item).split(" · ");
    const infoText = [method, videoLabel(infos[item.name])].filter(Boolean).join(" · ");
    const step = (by: number) => {
        const next = index + by;
        if (next < 0 || next >= items.length) return;
        setFailed(false);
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
        controls: true,
        // The file is already on the device; Download only copied it to ~/Downloads.
        // Picture-in-picture has no window to float in on game mode, and the
        // fullscreen button is replaced by Y (full window).
        controlsList: "nodownload nofullscreen",
        disablePictureInPicture: true,
        playsInline: true,
        onLoadedMetadata: sizeKnown,
        onLoadedData: frameReady,
        onError: () => { setFailed(true); frameReady(); },
        style: { background: "#000", display: "block", ...placeVideo(url) },
    })];
    // Steam's window, not this plugin's context. Known from the second render
    // on, which the box's layout effect brings before anything is painted.
    const screenWidth = page?.defaultView.innerWidth || 16;
    const screenHeight = page?.defaultView.innerHeight || 10;
    const remove = () => {
        if (!onDelete) return;
        closeModal?.();
        onDelete(item);
    };
    // The video box gets what the rest of the dialog leaves between Steam's bars.
    // One pixel spare: offset sizes are whole pixels, and the title line is not
    // (35.33 px with its 20 and 16 px text), so the dialog ran a fraction of a pixel
    // past the scroller, which then moved it on each focus change and touch drag.
    useLayoutEffect(() => {
        const fit = fitPlayerDialog(holder.current, (dialog: any) => dialog.offsetHeight - slot.current.offsetHeight + 1);
        if (fit?.box! > 0) setBoxMax(fit!.box);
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
    return h(ModalRoot, { closeModal },
        // One line on Deck's screen: Steam's Title class is 22 px, and at that size the
        // date, method, size, frame rate and counter (606 px) did not fit its 573 px.
        // Anything still too long ends in an ellipsis instead of a second line.
        h("div", { className: staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: "6px", display: "flex", alignItems: "center", gap: "12px", fontSize: "20px" } },
            h("span", { style: { flex: "1 1 auto", minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, date,
                infoText ? h("span", { style: { color: "#8b929a", fontSize: "16px" } }, ` · ${infoText}`) : null),
            h("span", { style: { color: "#8b929a", flex: "0 0 auto", fontVariantNumeric: "tabular-nums" } },
                `${index + 1} / ${items.length}`)),
        h(Focusable, {
            onActivate: toggle,
            onGamepadDirection: onDirection,
            onButtonDown,
            onOptionsButton: toggleFull,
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
                maxHeight: boxMax ? `${boxMax}px` : `calc(100vh - ${PLAYER_CHROME}px)`,
                background: "#000",
            } }))),
        box ? createPortal(renderVideo(), box) : null,
        // Kept in the page and only hidden, so the box never leaves the document.
        page ? createPortal(h("div", {
            ref: fullSlot,
            style: { position: "fixed", inset: 0, zIndex: 10000, background: "#000", display: full ? "block" : "none" },
        }), page.body) : null,
        h("div", { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", marginTop: "8px" } },
            h("div", { style: NOTE }, failed ? t("player.error") : t("player.hint")),
            // Hidden but kept while full: removing it shortened the modal, which
            // moved the video up and down while Steam's focus ring stayed where it
            // was. Up and down are blocked while full, so focus cannot reach it.
            onDelete ? h(DialogButton, {
                style: { width: "auto", minWidth: "100px", flex: "0 0 auto", visibility: full ? "hidden" : "visible" },
                onClick: remove,
            }, t("delete")) : null));
}
