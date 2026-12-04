// Layer 6: the recordings list, and the ways into the player.

import { Focusable, ModalRoot, showModal, staticClasses } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { listRecordings } from "./backend";
import { MENU_ECHO_MS, guardOpenEcho, markMenuOpen, markModalShown, menuReturnedAt } from "./focus";
import { PlayerModal, confirmDelete } from "./player";
import { ALBUM_COLUMNS, ALBUM_GAP, albumColumns, basename, durationLabel, recordingLabel, sizeLabel } from "./pure";
import { MODAL_TITLE, NOTE, h, t } from "./shared";
import { fitPlayerDialog } from "./steam-internals";

export function openRecordings() {
    listRecordings().then((data: any) => {
        guardOpenEcho();
        showModal(h(RecordingsModal, { data }));
    }).catch(() => {});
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
            onDelete: (item: any) => confirmDelete(item, () => {}),
        }));
    }).catch(() => {});
}
const ALBUM_CSS = `
.sr-card { box-sizing: border-box; border-radius: 6px; padding: 4px; outline: 2px solid transparent; }
.sr-card.gpfocus { outline-color: #ffffff; background: rgba(255, 255, 255, 0.08); }
.sr-thumb { position: relative; aspect-ratio: 16 / 10; background: #23262e; border-radius: 4px; overflow: hidden; }
.sr-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.sr-duration { position: absolute; right: 4px; bottom: 4px; padding: 0 4px; border-radius: 3px;
  background: rgba(0, 0, 0, 0.75); color: #fff; font-size: 11px; line-height: 16px; }
.sr-caption { font-size: 12px; line-height: 16px; margin-top: 4px; color: #dcdedf; }
.sr-caption span { color: #8b929a; }
`;

function AlbumCard({ item, baseUrl, columns, infos, onOpen, onDelete }: any) {
    const [info, setInfo] = useState<any>(infos[item.name] ?? null);
    const duration = info?.duration;
    const name = encodeURIComponent(item.name);
    // The thumbnail request makes the frame and the length, size and frame rate; then
    // read them. The card shows the length; the size and frame rate are kept for the
    // player, which shows them with the title.
    const onLoad = () => fetch(`${baseUrl}meta/${name}`).then((r) => r.json())
        .then((known) => { infos[item.name] = known; setInfo(known); }).catch(() => {});
    const [date, method] = recordingLabel(item).split(" · ");
    return h(Focusable, {
        className: "sr-card",
        // The cards and the gaps between them fill the row exactly, so it stays
        // centered; a last row that is short keeps the same card size.
        style: { flex: `0 0 calc((100% - ${(columns - 1) * ALBUM_GAP}px) / ${columns})` },
        onActivate: onOpen,
        onSecondaryButton: onDelete,
        onSecondaryActionDescription: t("delete"),
    },
        h("div", { className: "sr-thumb" },
            h("img", { src: `${baseUrl}thumb/${name}`, loading: "lazy", onLoad }),
            duration ? h("div", { className: "sr-duration" }, durationLabel(duration)) : null),
        h("div", { className: "sr-caption" }, date || item.name, h("br"),
            h("span", null, [method, sizeLabel(item.size)].filter(Boolean).join(" · "))));
}

function RecordingsModal({ data, closeModal }: any) {
    const [items, setItems] = useState(data?.items ?? []);
    const baseUrl = data?.base_url ?? "";
    // Each recording's meta by name, filled by the cards and the player.
    const infos = useRef<Record<string, any>>({}).current;
    const remove = (item: any) => confirmDelete(item, (left: any) => setItems(left ?? items.filter((i: any) => i.name !== item.name)));
    const play = (item: any) => {
        guardOpenEcho();
        showModal(h(PlayerModal, { items, baseUrl, infos, index: items.indexOf(item), onDelete: remove }));
    };
    useEffect(markModalShown, []);
    const title = useRef<any>(null);
    const [columns, setColumns] = useState(ALBUM_COLUMNS);
    // As wide as the player, then as many columns as fit cards of Deck's size.
    useLayoutEffect(() => {
        const fit = fitPlayerDialog(title.current);
        const width = title.current.offsetWidth;
        setColumns(albumColumns(width));
        return fit?.restore;
    }, []);
    // Rows of cards, so up/down and left/right move like a grid.
    const rows = [];
    for (let i = 0; i < items.length; i += columns) rows.push(items.slice(i, i + columns));
    return h(ModalRoot, { closeModal },
        h("style", null, ALBUM_CSS),
        h("div", { ref: title, className: staticClasses.Title, style: MODAL_TITLE }, t("recordings")),
        // Steam's footer already shows A, X and B; only an empty folder needs a line.
        items.length ? null : h("div", { style: { ...NOTE, marginBottom: "10px" } }, t("recordings.empty")),
        ...rows.map((row) => h(Focusable, {
            key: row[0].name,
            "flow-children": "row",
            style: { display: "flex", gap: `${ALBUM_GAP}px`, marginBottom: `${ALBUM_GAP}px` },
        }, ...row.map((item: any) => h(AlbumCard, {
            key: item.name, item, baseUrl, columns, infos,
            onOpen: () => play(item),
            onDelete: () => remove(item),
        })))));
}
