// Layer 6: a new version of the plugin: its card in the Settings tab, and the window with
// its release notes, from which it is updated. The backend finds, downloads and checks it
// (find_update and prepare_update in main.py), and Decky asks once more and installs it.

import { DialogButton, Focusable, ModalRoot, Navigation, ScrollPanelGroup, showModal, staticClasses } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { getState, getUpdateNotes, handOverUpdate, prepareUpdate } from "./backend";
import { Slot, guardOpenEcho, markModalShown } from "./focus";
import { notesIn, parseNotes } from "./pure";
import type { NoteBlock, NotePart } from "./pure";
import { ERROR_COLOR, LANG, LineIcon, MODAL_TITLE, NOTE, h, t } from "./shared";
import { fitDialogHeight, installThroughDecky, onStickScroll, takeSteamFocus } from "./steam-internals";

const ASK_MS = 1000;
const RULE = "1px solid rgba(255, 255, 255, 0.12)";
const UPDATE_ICON = [["path", { d: "M12 3v11.5M7 10l5 5 5-5" }], ["path", { d: "M4 16.5v2.5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2.5" }]];

// The button in Steam's blue; focused, it is white as any of Steam's.
const CARD_CSS = `.sr-update-open { display: flex !important; align-items: center; justify-content: center; gap: 7px; width: 100% !important; min-width: 0 !important; height: 32px; min-height: 0 !important; margin-top: 8px !important; padding: 0 12px !important; font-size: 14px !important; line-height: 20px !important; }
.sr-update-open:not(.gpfocus):not(:hover) { background: #1a9fff !important; color: #ffffff !important; }`;

// At the top of the Settings tab while there is a new version. Open to a press while
// recording too: its notes can be read then.
export function UpdateCard({ s }: any) {
    return h("div", { style: { margin: "4px 0 10px", padding: "10px 12px", borderRadius: "4px", background: "rgba(26, 159, 255, 0.14)" } },
        h("style", null, CARD_CSS),
        // The two under each other where they are too long for a line, a pre-release's, and
        // not broken at its "-".
        h("div", { style: { display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "baseline", columnGap: "8px", whiteSpace: "nowrap", fontSize: "14px", lineHeight: "20px", fontWeight: 600, color: "#ffffff" } },
            t("update.new", { version: s.update.version }),
            h("span", { style: { ...NOTE, fontWeight: 400 } }, t("update.current", { version: s.update.installed }))),
        s.update.error ? h("div", { style: { ...NOTE, marginTop: "2px", color: ERROR_COLOR } }, t("update.failed")) : null,
        h(Slot, { id: "update", menu: true }, h(DialogButton, { className: "sr-update-open", onClick: () => openUpdate(s) },
            h(LineIcon, { shapes: UPDATE_ICON, size: 16 }), h("span", null, t("update")))));
}

// What the button that looks for one says under its name.
export function updateLine(update: any): string {
    if (update.step === "checking") return t("update.checking");
    if (update.check_error) return t(`update.check.${update.check_error}`);
    if (update.version) return t("update.new", { version: update.version });
    return t(update.checked ? "update.latest" : "update.unchecked");
}

const inline = (parts: NotePart[]) => parts.map(({ text, bold }, key) => (bold ? h("b", { key, style: { color: "#ffffff" } }, text) : text));

// Gone where it does not load: the notes say the same in words.
function NoteImage({ url, alt }: any) {
    const [failed, setFailed] = useState(false);
    return failed ? null : h("img", { src: url, alt, style: { display: "block", width: "100%", borderRadius: "4px", marginBottom: "14px" }, onError: () => setFailed(true) });
}

// Drawn as text throughout: nothing in the notes gets into Steam's page as HTML.
export function noteBlock(block: NoteBlock, key: number) {
    if (block.kind === "image") return h(NoteImage, { key: block.url, url: block.url, alt: block.alt });
    if (block.kind === "heading") {
        return h("div", { key, style: { fontSize: "16px", lineHeight: "22px", fontWeight: 700, color: "#ffffff", margin: key ? "14px 0 6px" : "0 0 6px" } }, inline(block.parts));
    }
    if (block.kind === "item") {
        return h("div", { key, style: { display: "flex", gap: "8px", marginLeft: block.deep ? "18px" : 0, marginBottom: "6px" } },
            h("span", { style: { color: "#8b929a" } }, block.deep ? "◦" : "•"), h("div", { style: { flex: 1, minWidth: 0 } }, inline(block.parts)));
    }
    if (block.kind === "table") {
        const columns = Math.max(...block.rows.map((row) => row.length));
        return h("div", { key, style: { display: "grid", gridTemplateColumns: `1.6fr repeat(${columns - 1}, 1fr)`, margin: "4px 0 10px", fontSize: "13px", lineHeight: "18px" } },
            block.rows.flatMap((row, line) => Array.from({ length: columns }, (_, at) => h("div", {
                key: `${line}-${at}`, style: { padding: "4px 8px 4px 0", borderBottom: RULE, color: line ? "#dcdedf" : "#8b929a" },
            }, inline(row[at] ?? [])))));
    }
    return h("div", { key, style: { marginBottom: "8px" } }, inline(block.parts));
}

const BUTTON = { width: "auto", minWidth: "150px", height: "40px", minHeight: 0, flex: "none", padding: "0 18px" };
const STICK_SPEED = 0.25;  // of Steam's count: about 1100 pixels a second at most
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
export function UpdateModal({ notes: opened, s: known, error: failed = "", closeModal }: any) {
    const [notes, setNotes] = useState(opened);
    const [s, setS] = useState(known);
    const [error, setError] = useState(failed);
    const [getting, setGetting] = useState(false);
    // Closed while it was downloaded: Decky is not asked then.
    const open = useRef(true);
    useEffect(() => {
        markModalShown();
        open.current = true;
        const ask = () => getState().then((next: any) => { if (open.current) setS(next); }).catch(() => {});
        ask();
        const timer = setInterval(ask, ASK_MS);
        return () => { open.current = false; clearInterval(timer); };
    }, []);
    // The right stick scrolls the notes too, wherever the focus is.
    const text = useRef<any>(null);
    useEffect(() => {
        let top = 0;
        return onStickScroll((by) => {
            const box = text.current?.closest(".sr-notes");
            if (!box) return;
            // The box keeps whole pixels only: slow pushes add up here.
            if (Math.abs(box.scrollTop - top) > 1) top = box.scrollTop;
            top = Math.max(0, Math.min(box.scrollHeight - box.clientHeight, top + by * STICK_SPEED));
            box.scrollTop = top;
        });
    }, []);
    // As tall as the player's window, so that the buttons stay on the screen however long
    // the notes are.
    useLayoutEffect(() => {
        const box = text.current?.closest(".sr-notes");
        return box ? fitDialogHeight(box) : undefined;
    }, [notes.version]);
    // Notes that all fit have no scroll bar to show the focus with, and nothing to do with
    // it. Pictures come in later, and what the window says takes room from them.
    const [scrolls, setScrolls] = useState(true);
    useEffect(() => {
        const box = text.current?.closest(".sr-notes");
        if (!box) return;
        const look = () => setScrolls(box.scrollHeight > box.clientHeight);
        const sizes = new box.ownerDocument.defaultView.ResizeObserver(look);
        sizes.observe(box);
        sizes.observe(text.current);
        look();
        return () => sizes.disconnect();
    }, [notes.version]);
    // They have the focus as the window opens, to be read first; from notes that cannot
    // keep it, it goes on to Update, or Later while that is locked.
    const buttons = useRef<any>(null);
    useEffect(() => {
        const box = text.current?.closest(".sr-notes");
        if (scrolls || !box) return;
        const held = box.closest(".DialogContent")?.querySelector(".gpfocus");
        if (!held || box.contains(held)) takeSteamFocus(buttons.current?.querySelectorAll("button")[locked ? 1 : 0]);
    }, [scrolls]);
    const locked = !!s.update.busy && !getting;
    const busy = getting || s.update.step === "getting";
    const update = async () => {
        if (busy || locked) return;
        setGetting(true);
        setError("");
        try {
            const got = await prepareUpdate(notes.version);
            if (!open.current) return;
            if (got.error === "changed") {
                // The notes to read are another version's now, or it was taken back.
                const next = await getUpdateNotes();
                if (next.version) setNotes(next);
                setError(next.version ? "changed" : "withdrawn");
            }
            else if (got.error === "busy") setS(await getState());  // begun just now: locked, which says so
            else if (got.error) setError(got.error);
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
    return h(ModalRoot, { closeModal },
        h("div", { style: { display: "flex", alignItems: "baseline", gap: "10px", marginBottom: "12px" } },
            h("div", { className: staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: 0, paddingLeft: 0 } }, t("update.new", { version: notes.version })),
            h("div", { style: { fontSize: "14px", color: "#8b929a" } }, t("update.current", { version: s.update.installed }))),
        h("style", null, NOTES_CSS),
        // Up and down scroll it, and leave it at its ends, while something in it has the
        // focus and not itself: its whole text, as one.
        h(ScrollPanelGroup, { key: notes.version, className: "sr-notes", focusable: false, scrollStepPercent: 50, style: { overflowY: "auto" } }, h(Focusable, { ref: text, className: "sr-notes-text", focusable: scrolls, autoFocus: !failed, noFocusRing: true, style: {
            padding: "12px 10px 4px 0", fontSize: "14px", lineHeight: "20px", color: "#dcdedf", overflowWrap: "anywhere",
        } }, parseNotes(notesIn(notes.notes, LANG)).map(noteBlock))),
        say ? h("div", { style: { marginTop: "10px", fontSize: "13px", lineHeight: "18px", color: quiet ? NOTE.color : ERROR_COLOR } }, say) : null,
        h(Focusable, { ref: buttons, "flow-children": "row", style: { display: "flex", gap: "10px", marginTop: "12px" } },
            // Not disabled while it works, which would take the focus from it.
            h(DialogButton, { autoFocus: !!failed, style: { ...BUTTON, ...(busy ? { opacity: 0.6 } : {}) }, disabled: locked, onClick: update },
                t(busy ? "update.getting" : error && !quiet ? "update.again" : "update")),
            h(DialogButton, { style: BUTTON, onClick: () => closeModal?.() }, t("update.later")),
            h("div", { style: { flex: 1 } }),
            h(DialogButton, { style: BUTTON, onClick: () => {
                closeModal?.();
                Navigation?.CloseSideMenus?.();
                Navigation?.NavigateToExternalWeb?.(notes.page);
            } }, t("update.page"))));
}

// Decky's own window comes up, asks, and installs it. Where Decky cannot be asked, the
// zip goes where the user can install it from, and the window comes back to say so.
export async function askDecky(got: any, notes: any, s: any) {
    try {
        await installThroughDecky(got);
    }
    catch {
        const { path } = await handOverUpdate().catch(() => ({ path: "" }));
        showModal(h(UpdateModal, { notes, s, error: path ? "decky" : "nowhere" }));
    }
}

export function openUpdate(s: any) {
    getUpdateNotes().then((notes: any) => {
        if (!notes.version) return;
        guardOpenEcho();
        showModal(h(UpdateModal, { notes, s }));
    }).catch(() => {});
}
