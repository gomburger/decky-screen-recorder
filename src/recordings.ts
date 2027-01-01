// Layer 6: the recordings list, and the ways into the player.

import { DialogButton, Focusable, GamepadButton, ModalRoot, NavEntryPositionPreferences, showModal, staticClasses } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { deleteLeftover, deleteRecording, listRecordings } from "./backend";
import { GuardedConfirmModal, MENU_ECHO_MS, guardOpenEcho, markMenuOpen, markModalShown, menuReturnedAt } from "./focus";
import { PlayerModal, chooseTransfer, confirmDelete, useTransferState } from "./player";
import {
    ALBUM_COLUMNS, ALBUM_GAP, albumColumns, basename, clampPage, durationLabel, pageCount, pageSize,
    selectedNames, sizeLabel, togglePage, toggleSelected, transferLine,
} from "./pure";
import { watchInHdr } from "./viewer";
import { ButtonGlyph, ERROR_COLOR, MODAL_TITLE, NOTE, h, recordingName, t } from "./shared";
import { fitPlayerDialog, takeSteamFocus } from "./steam-internals";

export function openRecordings() {
    listRecordings().then((data: any) => {
        guardOpenEcho();
        showModal(h(RecordingsModal, { data }));
    }).catch(() => {});
}

// Shows a recording in HDR, in a window of its own, then the list again on the one shown
// last there, or the player over it where that did not work.
function watch(item: any, at: number, close: () => void) {
    watchInHdr(item.name, at, close).then((ended) => ended && listRecordings().then((data: any) => {
        guardOpenEcho();
        showModal(h(RecordingsModal, { data, at: ended.name, playing: !!ended.error }));
    })).catch(() => {});
}

// The player straight away, with the whole list for L1/R1. A recording that is
// no longer in the save folder (deleted, or the folder changed) opens the list.
let lastOpenAt = 0;
const LAST_OPEN_DEDUPE_MS = 500;

export function openLastRecording(path: string) {
    const at = Date.now();
    if (at - lastOpenAt < LAST_OPEN_DEDUPE_MS || at - menuReturnedAt < MENU_ECHO_MS) return;
    lastOpenAt = at;
    // Focus comes back to this row when the panel is rebuilt after the modal.
    markMenuOpen("last");
    listRecordings().then((data: any) => {
        const items = data?.items ?? [];
        const index = items.findIndex((item: any) => item.name === basename(path));
        guardOpenEcho();
        if (index < 0) {
            showModal(h(RecordingsModal, { data }));
            return;
        }
        showModal(h(PlayerModal, {
            items, baseUrl: data.base_url ?? "", index,
            onDelete: (item: any, deleted: () => void) => confirmDelete(item, () => deleted()),
            onWatch: watch,
        }));
    }).catch(() => {});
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

function AlbumCard({ item, baseUrl, columns, infos, selecting, selected, onOpen, onDelete, onSelect, onCancel, onButtonDown }: any) {
    const [info, setInfo] = useState<any>(infos[item.name] ?? null);
    const duration = info?.duration;
    const name = encodeURIComponent(item.name);
    // The thumbnail request makes the frame and the length, size and frame rate; then
    // read them. The card shows the length; the size and frame rate are kept for the
    // player, which shows them with the title.
    const onLoad = () => fetch(`${baseUrl}meta/${name}`).then((r) => r.json())
        .then((known) => { infos[item.name] = known; setInfo(known); }).catch(() => {});
    const [date, ...made] = recordingName(item).split(" · ");
    return h(Focusable, {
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
    },
        h("div", { className: "sr-thumb" },
            h("img", { src: `${baseUrl}thumb/${name}`, loading: "lazy", onLoad }),
            selecting ? h("div", { className: "sr-check" }, selected ? "✓" : "") : null,
            duration ? h("div", { className: "sr-duration" }, durationLabel(duration)) : null),
        h("div", { className: "sr-caption" }, date || item.name, h("br"),
            h("span", null, [...made, sizeLabel(item.size)].join(" · "))));
}

// A capture left on a drive that was pulled out (the backend's leftover_captures):
// shown first, being saved, waiting for the recording now to end, or failed.
// Nothing to play or pick; only a failed one can be deleted, with X.
function RecoveringCard({ item, columns, onCancel, onButtonDown, onDelete }: any) {
    const [date] = recordingName(item).split(" · ");
    const failed = item.status === "failed";
    const label = t(failed ? "recovering.failed" : item.status === "waiting" ? "recovering.waiting" : "recovering");
    return h(Focusable, {
        className: "sr-card",
        style: { flex: `0 0 calc((100% - ${(columns - 1) * ALBUM_GAP}px) / ${columns})` },
        onActivate: () => {},
        onSecondaryButton: failed ? onDelete : undefined,
        onSecondaryActionDescription: failed ? t("delete") : undefined,
        onCancelButton: onCancel,
        onButtonDown,
    },
        h("div", { className: "sr-thumb sr-recovering", style: failed ? { color: ERROR_COLOR } : undefined }, label),
        h("div", { className: "sr-caption" }, date || item.name, h("br"), h("span", null, label)));
}

// at: the recording to begin on, and playing, to play at once.
function RecordingsModal({ data, at, playing, closeModal }: any) {
    const [items, setItems] = useState(data?.items ?? []);
    const [recovering, setRecovering] = useState<any[]>(data?.recovering ?? []);
    const baseUrl = data?.base_url ?? "";
    // Each recording's meta by name, filled by the cards and the player.
    const infos = useRef<Record<string, any>>({}).current;
    // The menu button starts a selection of recordings to copy or move; B or the
    // menu button again ends it.
    const [selecting, setSelecting] = useState(false);
    const [selected, setSelected] = useState<Set<string>>(() => new Set());
    // Why the last copy or move did not start.
    const [notice, setNotice] = useState("");
    const state = useTransferState();
    const transfer = state?.transfer;
    const line = transferLine(transfer);
    // From a card, or from the player, which goes on to the next one (deleted).
    const remove = (item: any, deleted?: () => void) => confirmDelete(item, (left: any) => {
        setItems(left ?? items.filter((i: any) => i.name !== item.name));
        deleted?.();
    });
    const play = (item: any) => {
        guardOpenEcho();
        showModal(h(PlayerModal, { items, baseUrl, infos, index: items.indexOf(item), onDelete: remove,
            onWatch: (shown: any, seconds: number, close: () => void) => watch(shown, seconds, () => { close(); closeModal?.(); }) }));
    };
    const endSelection = () => {
        setSelecting(false);
        setSelected(new Set());
    };
    const select = (item: any) => {
        setSelecting(true);
        setNotice("");
        setSelected((last) => toggleSelected(last, item.name));
    };
    const onCancel = (event: any) => {
        if (!selecting) return false;
        event?.stopPropagation?.();
        endSelection();
        return true;
    };
    const names = selectedNames(items, selected);
    const start = (mode: "copy" | "move") => {
        setNotice("");
        chooseTransfer(names, mode, state?.transfer_start || state?.output_dir || "").then((started) => {
            if (started?.error) setNotice(t(`err.${started.error}`));
            else if (started) endSelection();
        });
    };
    // Deletes the selection after asking, one by one, then reads the list again.
    const removeSelected = () => {
        const doomed = names;
        guardOpenEcho();
        showModal(h(GuardedConfirmModal, {
            strTitle: t("delete.many.title", { count: doomed.length }),
            strDescription: t("delete.many.body"),
            strOKButtonText: t("delete"),
            onOK: () => doomed.reduce((done: Promise<any>, name: string) =>
                done.then(() => deleteRecording(name).catch(() => null)), Promise.resolve())
                .then(() => listRecordings())
                .then((next: any) => {
                    if (next?.items) setItems(next.items);
                    endSelection();
                })
                .catch(() => {}),
        }));
    };
    // A page at a time, in whole rows; the player still gets every recording.
    const [columns, setColumns] = useState(ALBUM_COLUMNS);
    const size = pageSize(columns);
    const [page, setPage] = useState(0);
    const pages = pageCount(items.length, size);
    const current = clampPage(page, items.length, size);
    const shown = items.slice(current * size, (current + 1) * size);
    // Steam keeps focus and the scroll where they were on the new page.
    const turnPage = (by: number) => setPage(clampPage(current + by, items.length, size));
    const onButtonDown = (event: any) => {
        const button = event?.detail?.button;
        if (button === GamepadButton.BUMPER_LEFT) turnPage(-1);
        else if (button === GamepadButton.BUMPER_RIGHT) turnPage(1);
    };
    // A capture that could not be recovered goes after asking.
    const removeLeftover = (item: any) => {
        guardOpenEcho();
        showModal(h(GuardedConfirmModal, {
            strTitle: t("recovering.delete.title"),
            strDescription: t("recovering.delete.body"),
            strOKButtonText: t("delete"),
            onOK: () => deleteLeftover(item.folder).then((next: any) => {
                if (next?.items) setItems(next.items);
                if (next?.recovering) setRecovering(next.recovering);
            }).catch(() => {}),
        }));
    };
    // Read again when a save ends (finished counts it, status leaves "saving")
    // while captures are being recovered: each comes in as its recording.
    useEffect(() => {
        if (!recovering.length || !state || state.status === "saving") return;
        listRecordings().then((next: any) => {
            if (!next?.items) return;
            setItems(next.items);
            setRecovering(next.recovering ?? []);
        }).catch(() => {});
    }, [state?.status, state?.finished]);
    // A move takes recordings out of the save folder, a cut adds one: the list follows each.
    const moved = ["move", "trim"].includes(transfer?.mode) ? `${transfer.id}:${transfer.done}:${transfer.running}` : "";
    useEffect(() => {
        if (!moved) return;
        listRecordings().then((next: any) => {
            const left = next?.items;
            if (!left) return;
            setItems(left);
            setSelected((last) => new Set(selectedNames(left, last)));
        }).catch(() => {});
    }, [moved]);
    useEffect(markModalShown, []);
    const title = useRef<any>(null);
    const first = at ? items.findIndex((item: any) => item.name === at) : -1;
    // As wide as the player, then as many columns as fit cards of Deck's size.
    useLayoutEffect(() => {
        const count = () => setColumns(albumColumns(title.current.offsetWidth));
        const fit = fitPlayerDialog(title.current, undefined, count);
        count();
        if (first >= 0) setPage(Math.floor(first / pageSize(albumColumns(title.current.offsetWidth))));
        return fit?.restore;
    }, []);
    // Focus on it once its card is there, after Steam's own on the first one.
    useEffect(() => {
        if (first < 0) return;
        const until = Date.now() + BEGIN_LIMIT_MS;
        const timer = setInterval(() => {
            const card = title.current?.parentNode?.querySelector(`[data-name="${at}"]`);
            if (!card && Date.now() < until) return;
            clearInterval(timer);
            takeSteamFocus(card);
            if (playing) play(items[first]);
        }, BEGIN_LOOK_MS);
        return () => clearInterval(timer);
    }, []);
    // Rows of cards, so up/down and left/right move like a grid. Up or down, into the
    // card nearest across: Steam otherwise went to the row's first or last focused one.
    const across = { navEntryPreferPosition: NavEntryPositionPreferences.MAINTAIN_X };
    const rows = [];
    const cards = current === 0 ? [...recovering.map((item: any) => ({ ...item, recovering: true })), ...shown] : shown;
    for (let i = 0; i < cards.length; i += columns) rows.push(cards.slice(i, i + columns));
    const button = (label: string, onClick: () => void, disabled = false) =>
        h(DialogButton, { style: ACTION_BUTTON, onClick, disabled, onCancelButton: onCancel }, label);
    return h(ModalRoot, { closeModal },
        h("style", null, ALBUM_CSS),
        h("div", { ref: title, className: "sr-head" },
            h("div", { className: staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: 0, flex: "0 0 auto" } }, t("recordings")),
            selecting ? h(Focusable, { className: "sr-actions", "flow-children": "row", onCancelButton: onCancel },
                h("div", { className: "sr-fit", style: NOTE }, t("select.count", { count: names.length })),
                button(t("copy"), () => start("copy"), !names.length || !!line),
                button(t("move"), () => start("move"), !names.length || !!line),
                button(t("delete"), removeSelected, !names.length || !!line),
                // This page: all of it, or, when it all is, none of it.
                button(t(shown.length && shown.every((item: any) => selected.has(item.name)) ? "select.none" : "select.all"), () => setSelected((last) => togglePage(last, shown.map((item: any) => item.name)))))
            : items.length ? h("div", { className: "sr-actions" },
                line ? h("div", { style: { flex: "0 1 260px", minWidth: 0 } },
                    h("div", { className: "sr-fit", style: { ...NOTE, fontVariantNumeric: "tabular-nums" } }, t(line.key, line.values)),
                    h("div", { className: "sr-bar" }, h("div", { style: { width: `${line.values.percent}%` } })))
                // L1 and R1 on either side of the page, which reads like the player's count.
                : pages > 1 ? h("div", { className: staticClasses.Title, style: PAGE_COUNT },
                    h(ButtonGlyph, { name: "l1" }), `${current + 1} / ${pages}`, h(ButtonGlyph, { name: "r1" })) : null) : null),
        // Steam's footer already shows A, X, the menu button and B; only an empty
        // folder needs a line.
        items.length || recovering.length ? null : h("div", { style: { ...NOTE, marginBottom: "10px" } }, t("recordings.empty")),
        notice ? h("div", { style: { ...NOTE, color: ERROR_COLOR, marginBottom: "10px" } }, notice) : null,
        ...rows.map((row) => h(Focusable, {
            key: row[0].name,
            "flow-children": "row",
            ...across,
            style: { display: "flex", gap: `${ALBUM_GAP}px`, marginBottom: `${ALBUM_GAP}px` },
        }, ...row.map((item: any) => item.recovering ? h(RecoveringCard, { key: item.name, item, columns, onCancel, onButtonDown, onDelete: () => removeLeftover(item) }) : h(AlbumCard, {
            key: item.name, item, baseUrl, columns, infos, selecting,
            selected: selected.has(item.name),
            onOpen: () => play(item),
            onDelete: () => remove(item),
            onSelect: () => select(item),
            onCancel,
            onButtonDown,
        })))),
        pages > 1 ? h(Focusable, {
            "flow-children": "row",
            ...across,
            style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "12px" },
            onCancelButton: onCancel,
            onButtonDown,
        },
            h(DialogButton, { style: ACTION_BUTTON, disabled: current === 0, onClick: () => turnPage(-1) }, t("page.prev")),
            h("div", { style: { ...NOTE, fontVariantNumeric: "tabular-nums" } }, t("page.count", { page: current + 1, pages })),
            h(DialogButton, { style: ACTION_BUTTON, disabled: current === pages - 1, onClick: () => turnPage(1) }, t("page.next"))) : null);
}
