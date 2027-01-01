// Layer 6: choosing a shortcut, the recording's or the replay's: two buttons, called as
// Steam Deck's are on every controller.

import { DialogButton, Dropdown, Focusable, ModalRoot, showModal, staticClasses } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { cancelShortcutCapture, captureShortcut, listenState, setReplayShortcutButtons, setShortcutButtons } from "./backend";
import { GuardedConfirmModal, guardOpenEcho, markModalShown } from "./focus";
import { ButtonGlyph, LineIcon, MODAL_TITLE, NOTE, RESET_SHAPES, WARN_COLOR, buttonLabel, glyphText, h, t } from "./shared";
import { holdGamepad, narrowDialog, openSteamRecordingSettings, steamRecordingOff, takeSteamFocus } from "./steam-internals";

export const shortcutLabel = (buttons: string[]) => buttons.map(buttonLabel).join(" + ");

export const shortcutGlyphs = (buttons: string[]) => h("span", { style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "8px" } },
    h(ButtonGlyph, { key: buttons[0], name: buttons[0] }), "+", h(ButtonGlyph, { key: buttons[1], name: buttons[1] }));

// What Steam does with STEAM and each button, where it is left as it comes.
const STEAM_USES: Record<string, string> = {
    a: "record", b: "quit", x: "keyboard", y: "marker", r1: "screenshot", l1: "magnifier", view: "reader",
    l2: "click", r2: "click", up: "clip", down: "key", left: "key", right: "key",
};
export function steamUse(buttons: string[]): string {
    return buttons.includes("steam") ? STEAM_USES[buttons.find((name) => name !== "steam") ?? ""] ?? "" : "";
}

// Most other controllers have none of these.
const DECK_ONLY = ["qam", "l4", "r4", "l5", "r5"];
// What to know of the shortcut on a controller that is not the handheld's own.
export function otherControllers(buttons: string[]): string {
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
const KINDS: Record<string, any> = {
    record: { title: "shortcut.title", store: setShortcutButtons, same: "shortcut.same.replay" },
    replay: { title: "replay.shortcut.title", store: setReplayShortcutButtons, same: "shortcut.same" },
};

// taken: the other shortcut's buttons.
export function ShortcutModal({ kind = "record", buttons, chosen, taken = [], onSaved, closeModal }: any) {
    const { title, store, same } = KINDS[kind];
    useEffect(markModalShown, []);
    const [pair, setPair] = useState<string[]>(chosen);
    const [pressing, setPressing] = useState(false);
    const [pressed, setPressed] = useState<string[]>([]);
    const [notice, setNotice] = useState("");
    const element = useRef<HTMLElement | null>(null);
    const pressButton = useRef<HTMLElement | null>(null);
    const gone = useRef(false);
    const canceled = useRef(false);
    useLayoutEffect(() => narrowDialog(element.current, MODAL_WIDTH), []);
    useEffect(() => () => {
        gone.current = true;
        cancelShortcutCapture().catch(() => {});
    }, []);

    useEffect(() => listenState((state: any) => setPressed(state.shortcut_pressed ?? [])), []);

    const press = () => {
        // By touch or a mouse: a controller's buttons are what is waited for.
        if (pressing) {
            canceled.current = true;
            cancelShortcutCapture().catch(() => {});
            return;
        }
        canceled.current = false;
        setPressed([]);
        setPressing(true);
        setNotice("");
        // The buttons are only to be heard here, not to work in the modal.
        const page = element.current?.ownerDocument;
        const release = page ? holdGamepad(page) : () => {};
        captureShortcut().then((result: any) => {
            if (gone.current) return;
            if (result?.buttons?.length === 2) setPair(result.buttons);
            else if (!canceled.current) setNotice(t("shortcut.two"));
        }).catch(() => {}).finally(() => {
            setTimeout(release, RELEASE_ECHO_MS);
            if (!gone.current) setPressing(false);
        });
    };
    // Back to what is stored. The focus would go with the button, which has nothing more to do.
    const reset = () => {
        setPair(chosen);
        setNotice("");
        takeSteamFocus(pressButton.current);
    };
    const isTaken = pair.every((name) => taken.includes(name));
    const save = () => store(pair).then((state: any) => {
        onSaved(state);
        closeModal?.();
    }).catch(() => {});
    const confirm = () => {
        if (pressing || isTaken) return;
        if (steamUse(pair) !== "record" || steamRecordingOff()) {
            save();
            return;
        }
        guardOpenEcho();
        showModal(h(GuardedConfirmModal, {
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
    const list = (index: number, label: string) => h("div", { style: { flex: 1, minWidth: 0 } }, h(Dropdown, {
        menuLabel: t(label),
        rgOptions: buttons.filter((name: string) => held || name !== pair[1 - index]).map((data: string) => ({ data, label: h(ButtonGlyph, { key: data, name: data }) })),
        selectedOption: held ? pressed[index] : pair[index],
        strDefaultLabel: "\u00a0",
        disabled: pressing && !held,  // dim, but for what is being pressed
        onChange: (option: any) => setPair((last) => last.map((name, at) => (at === index ? option.data : name))),
    }));
    const use = steamUse(pair);
    const button = (label: string, onClick: () => void, style: any = { flex: 1, minWidth: 0 }) => h(DialogButton, { style, onClick }, label);
    return h(ModalRoot, { closeModal },
        h("div", { ref: element, className: staticClasses.Title, style: MODAL_TITLE }, t(title)),
        h(Focusable, { "flow-children": "row", style: { ...ROW, alignItems: "center" } },
            list(0, "shortcut.first"), "+", list(1, "shortcut.second"),
            h("div", { ref: pressButton, style: { flex: "none" } }, button(t(pressing ? "shortcut.waiting" : "shortcut.press"), press, PRESS_BUTTON)),
            h(DialogButton, {
                style: RESET_BUTTON, onClick: reset, disabled: pressing || pair.join() === chosen.join(),
                "aria-label": t("shortcut.reset"), onOKActionDescription: t("shortcut.reset"),
            }, h(LineIcon, { shapes: RESET_SHAPES }))),
        // Without anything else to say, that the game may get the buttons too. Both lines have the
        // height of those with a picture in them: the popup is centered, and would move with theirs.
        h("div", { style: { ...NOTE, minHeight: "34px", margin: "12px 0", color: !pressing && (notice || isTaken || use) ? WARN_COLOR : NOTE.color } },
            pressing ? t("shortcut.two") : notice || (isTaken ? t(same) : use ? t("shortcut.steam", { use: t(`shortcut.steam.${use}`) }) : glyphText(t("shortcut.game")))),
        h("div", { style: { ...NOTE, minHeight: "18px", margin: "-10px 0 10px" } }, pressing ? "" : glyphText(otherControllers(pair))),
        h(Focusable, { "flow-children": "row", style: ROW },
            button(t("shortcut.save"), confirm),
            button(t("shortcut.cancel"), () => closeModal?.())));
}

export function openShortcut(kind: "record" | "replay", s: any, onSaved: (state: any) => void) {
    const { shortcut_buttons: record, replay_shortcut_buttons: replay } = s.prefs;
    const [chosen, taken] = kind === "replay" ? [replay, record] : [record, replay];
    guardOpenEcho();
    showModal(h(ShortcutModal, { kind, buttons: s.buttons, chosen, taken, onSaved }));
}
