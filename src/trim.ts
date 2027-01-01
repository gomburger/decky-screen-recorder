// Layer 5: cutting a part out of the recording in the player: what the controller and
// touch do meanwhile, the bar it is chosen on, and saving it as a recording of its own.

import { GamepadButton } from "@decky/ui";
import { useEffect, useRef, useState } from "react";
import { cancelTransfer, getState, trimPoints, trimRecording } from "./backend";
import { SEEK_SECONDS, aboutSize, cutSide, isWhole, moveCut, setCut, trimTime } from "./pure";
import type { CutSide } from "./pure";
import { ButtonGlyph, NOTE, h, t } from "./shared";
import { takeSteamFocus } from "./steam-internals";

// The bar's room under the video, which the video gives up: the times, clear of the picture,
// and the handles.
export const TRIM_BAR_HEIGHT = 50;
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
export function useTrim(video: any, holder: any, transfer: any, confirm: (trim: any, save: () => void) => void, onSaved: (name: string) => Promise<any>) {
    const [trim, setTrim] = useState<any>(null);
    // As it is now: more than one press can come before the next drawing.
    const now = useRef<any>(null);
    const change = (more: any) => {
        now.current = more && { ...now.current, ...more };
        setTrim(now.current);
    };

    // The picture at the handle that moves. One seek at a time: the last place asked for
    // meanwhile is next, the ones between are left out.
    const wanted = useRef<number | null>(null);
    const seekOn = () => {
        const element = video.current;
        if (!element || wanted.current === null || element.seeking) return;
        element.currentTime = wanted.current;
        wanted.current = null;
    };
    const show = (seconds: number) => {
        wanted.current = Math.min(Math.max(seconds, INTO_PICTURE_SEC), now.current.duration - INTO_PICTURE_SEC);
        seekOn();
    };
    const showHandle = () => {
        const { start, end, side } = now.current;
        show(side === "start" ? start + INTO_PICTURE_SEC : end - INTO_PICTURE_SEC);
    };

    // What to say where it cannot be cut, "" once it is being cut. shown: whether the player
    // still shows it as the answer comes; else nothing comes of it.
    const begin = (item: any, shown = () => true): Promise<string> => trimPoints(item.name).then((points: any) => {
        if (!shown()) return "";
        if (!(points?.duration > 1)) return "trim.cannot";
        video.current?.pause();
        change({ name: item.name, size: item.size, ...points, start: points.keys[0], end: points.duration, side: "start", held: null, at: null, playing: false, saving: false, job: null, error: "" });
        showHandle();
        return "";
    }, () => (shown() ? "trim.cannot" : ""));
    // The window it was chosen in gives focus back to what opened it, which is hidden now.
    const on = !!trim;
    useEffect(() => {
        if (!on) return;
        takeSteamFocus(holder.current);
        const timer = setTimeout(() => takeSteamFocus(holder.current), 200);
        return () => clearTimeout(timer);
    }, [on]);

    const head = useRef<any>(null);
    // Stopped, it stays there; at its end, back to the handle.
    const stop = (ended = false) => {
        const element = video.current;
        element?.pause();
        change({ playing: false, at: ended || !element ? null : element.currentTime });
        if (now.current.at === null) showHandle();
    };
    const preview = () => {
        const element = video.current;
        if (!element || now.current.saving) return;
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
    useEffect(() => {
        const view = holder.current?.ownerDocument.defaultView;
        if (!playing || !view) return;
        let frame = 0;
        const follow = () => {
            if (!now.current) return;
            const element = video.current;
            if (!element || element.ended || element.currentTime >= now.current.end) {
                stop(true);
                return;
            }
            if (head.current) head.current.style.left = `${100 * element.currentTime / now.current.duration}%`;
            frame = view.requestAnimationFrame(follow);
        };
        frame = view.requestAnimationFrame(follow);
        return () => view.cancelAnimationFrame(frame);
    }, [playing]);

    const place = (cut: any) => {
        if (now.current.playing) video.current?.pause();
        change({ ...cut, at: null, playing: false, error: "" });
        showHandle();
    };
    const run = useRef({ by: 0, at: 0, count: 0 }).current;
    // A step, or much further once it is held down.
    const move = (by: number, repeated?: boolean) => {
        const at = Date.now();
        const goesOn = run.by === by && (repeated ?? at - run.at < HELD_MS);
        Object.assign(run, { by, at, count: goesOn ? run.count + 1 : 0 });
        place(moveCut(now.current, by * (run.count >= HELD_AFTER ? now.current.duration / HELD_STEPS : 1e-3)));
    };
    // While it plays, within the part.
    const seek = (by: number) => {
        const { start, end } = now.current;
        const from = wanted.current ?? video.current?.currentTime ?? start;
        show(Math.min(Math.max(from + by * SEEK_SECONDS, start), end));
    };
    // The held handle, or only what is shown, of all of the recording; whether it went further.
    const look = (by: number) => {
        const { saving, playing, held, at, side, start, end, duration } = now.current;
        if (saving || playing) return false;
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
    const lookTimer = useRef<any>(undefined);
    const letGo = () => clearTimeout(lookTimer.current);
    useEffect(() => letGo, []);
    // Until it is let go of, there is no further to go, or anything else is done, another of
    // these too. Where focus has gone elsewhere, nothing tells of the letting go.
    const lookOn = (by: 1 | -1, count = 0) => {
        if (!look(by * (count >= HELD_AFTER ? Math.max(LOOK_SEC, now.current.duration / HELD_STEPS) : LOOK_SEC))) return;
        const after = now.current;
        lookTimer.current = setTimeout(() => {
            if (now.current === after && holder.current?.ownerDocument.hasFocus()) lookOn(by, count + 1);
        }, count ? LOOK_AGAIN_MS : LOOK_HELD_MS);
    };
    const choose = (side: CutSide) => { if (!now.current.saving) place({ side }); };
    // A takes hold of the handle and lets go of it where it is, B back where it was.
    const hold = () => {
        const { saving, held, start, end } = now.current;
        if (!saving) place({ held: held ? null : { start, end } });
    };
    const putBack = () => place({ ...now.current.held, held: null });
    // From touch or the mouse: the handle nearest to where it went down.
    const put = (seconds: number, first: boolean) => {
        if (now.current.saving) return;
        const side = first ? cutSide(now.current, seconds) : now.current.side;
        place({ side, held: null, ...setCut({ ...now.current, side }, seconds) });
    };

    const ended = (job: any) => {
        if (!job || now.current?.job !== job.id || job.running) return;
        change({ job: null });
        wanted.current = null;
        if (job.done) onSaved(job.name).catch(() => {}).then(() => change(null));
        else change({ saving: false, error: job.cancelled ? "" : "trim.failed" });
    };
    const save = () => {
        if (now.current.saving || isWhole(now.current)) return;
        if (now.current.playing) stop();
        letGo();
        confirm(now.current, saveNow);
    };
    const saveNow = () => {
        // Left meanwhile, or asked twice.
        if (!now.current || now.current.saving) return;
        const { name, start, end } = now.current;
        change({ saving: true, held: null, error: "" });
        trimRecording(name, start, end).then((started: any) => {
            // B was pressed before there was anything to stop.
            if (!now.current?.saving) {
                if (!started?.error) cancelTransfer().catch(() => {});
            }
            else if (started?.error) change({ saving: false, error: started.error === "transfer_no_space" ? "trim.no_space" : started.error === "transfer_busy" ? "transfer.busy" : "trim.failed" });
            else {
                change({ job: started.id });
                getState().then((state: any) => ended(state?.transfer)).catch(() => {});
            }
        }).catch(() => now.current?.saving && change({ saving: false, error: "trim.failed" }));
    };
    const job = trim?.job ?? null;
    useEffect(() => ended(transfer), [job, transfer?.id, transfer?.running]);
    useEffect(() => {
        if (job === null) return;
        const timer = setInterval(() => getState().then((state: any) => {
            // The plugin has begun anew meanwhile, and knows of no such job.
            if (state && now.current?.job === job && state.transfer?.id !== job) change({ saving: false, job: null, error: "trim.failed" });
            else ended(state?.transfer);
        }).catch(() => {}), SAVE_ASK_MS);
        return () => clearInterval(timer);
    }, [job]);
    // B: the handle back, or back to the player, or to choosing while it is being saved.
    const cancel = () => {
        if (now.current.job !== null) {
            cancelTransfer().catch(() => {});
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
    const during = (act: (...given: any[]) => any) => (...given: any[]) => (now.current ? act(...given) : true);
    const press = { preview: during(preview), save: during(save), cancel: during(cancel), choose: during(choose), hold: during(hold), put: during(put) };
    // The video's Focusable while a part is chosen: nothing else has focus then.
    const props = {
        onActivate: press.hold,
        onOKActionDescription: t(isHeld ? "trim.done" : "trim.adjust"),
        onGamepadDirection: during((event: any) => {
            const { button, is_repeat } = event?.detail ?? {};
            const by = button === GamepadButton.DIR_LEFT ? -1 : button === GamepadButton.DIR_RIGHT ? 1 : 0;
            if (by && now.current.playing) seek(by);
            else if (by && now.current.held) move(by, is_repeat);
            else if (by) choose(by < 0 ? "start" : "end");
            return true;
        }),
        onButtonDown: during((event: any) => {
            const { button, is_repeat } = event?.detail ?? {};
            if (is_repeat) return;
            if (button === GamepadButton.BUMPER_LEFT) lookOn(-1);
            else if (button === GamepadButton.BUMPER_RIGHT) lookOn(1);
        }),
        onButtonUp: (event: any) => {
            const button = event?.detail?.button;
            if (button === GamepadButton.BUMPER_LEFT || button === GamepadButton.BUMPER_RIGHT) letGo();
        },
        onOptionsButton: isHeld ? undefined : press.preview,
        onOptionsActionDescription: isHeld ? undefined : t(playing ? "trim.stop" : "trim.preview"),
        onSecondaryButton: isHeld ? undefined : press.save,
        onSecondaryActionDescription: isHeld ? undefined : t("trim.save"),
        onCancelActionDescription: t(isHeld ? "trim.revert" : "transfer.cancel"),
        onCancelButton: (event: any) => {
            event?.stopPropagation?.();
            press.cancel();
            return true;
        },
    };
    return { trim, begin, props, seekOn, press, head, percent: transfer?.id === job && transfer?.running ? transfer.percent : 0 };
}

// "0:33.0 · about 64 MB", in place of the player's count.
export function trimLength(trim: any): string {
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
export function TrimBar({ trim, put, head }: any) {
    const { start, end, duration, side, at: looked } = trim;
    const dragging = useRef(false);
    const percent = (seconds: number) => `${100 * seconds / duration}%`;
    const at = (event: any) => {
        const { left, width } = event.currentTarget.getBoundingClientRect();
        return (event.clientX - left) / width * duration;
    };
    const goes = (by: number) => { const { [side as CutSide]: to } = moveCut(trim, by * 1e-3); return to !== trim[side]; };
    // The time of the place looked at is shown in place of one it would be over.
    const near = (seconds: number) => looked !== null && Math.abs(looked - seconds) < 1.5 * AT_EDGE * duration;
    const lift = () => { dragging.current = false; };
    const time = (which: CutSide, seconds: number, left: string) => h("div", { style: {
        ...TIME, left, textAlign: (which === "start") === (seconds > AT_EDGE * duration && seconds < (1 - AT_EDGE) * duration) ? "right" : "left", color: which === side ? "#ffffff" : NOTE.color, fontWeight: which === side ? "bold" : "normal",
    } }, trimTime(seconds));
    const handle = (which: CutSide, seconds: number) => h("div", { style: {
        ...HANDLE, left: percent(seconds), marginLeft: which === "start" ? "-8px" : 0, background: which !== side ? "#dfe3e6" : trim.held ? "#1a9fff" : "#ffffff",
        outline: which === side ? "2px solid #ffffff" : "none", outlineOffset: trim.held ? 0 : "2px",
    } }, trim.held && which === side ? h("svg", { viewBox: "0 0 44 14", width: 44, height: 14, fill: "#ffffff", style: { position: "absolute", top: "5px", left: "-18px" } },
        ...[["M8 1v12L1 7z", -1], ["M36 1v12l7-6z", 1]].map(([d, by]: any) => h("path", { key: by, d, opacity: goes(by) ? 1 : 0.3 }))) : null);
    return h("div", {
        // Beyond the bar's ends too, where a handle is at one.
        style: { position: "relative", height: `${TRIM_BAR_HEIGHT}px`, touchAction: "none", cursor: "pointer" },
        onPointerDown: (event: any) => {
            event.preventDefault();
            event.currentTarget.setPointerCapture?.(event.pointerId);
            dragging.current = true;
            put(at(event), true);
        },
        onPointerMove: (event: any) => { if (dragging.current) put(at(event), false); },
        onPointerUp: lift,
        onPointerCancel: lift,
    },
        near(start) ? null : time("start", start, `min(max(0px, ${percent(start)} - ${TIME_WIDTH}px), 100% - ${2 * TIME_WIDTH + 8}px)`),
        near(end) ? null : time("end", end, `min(max(${TIME_WIDTH + 8}px, ${percent(end)}), 100% - ${TIME_WIDTH}px)`),
        h("div", { style: { position: "absolute", top: `${BAR_TOP}px`, left: 0, right: 0, height: "12px", borderRadius: "6px", background: "#3d4450", pointerEvents: "none" } }),
        h("div", { style: { position: "absolute", top: `${BAR_TOP}px`, left: percent(start), width: percent(end - start), height: "12px", background: "#1a9fff", pointerEvents: "none" } }),
        looked !== null ? h("div", { style: { ...TIME, left: `min(max(0px, ${percent(looked)} - ${TIME_WIDTH / 2}px), 100% - ${TIME_WIDTH}px)`, textAlign: looked < AT_EDGE / 2 * duration ? "left" : looked > (1 - AT_EDGE / 2) * duration ? "right" : "center", color: "#ffffff", fontWeight: "bold" } }, trimTime(looked)) : null,
        trim.playing || looked !== null ? h("div", { ref: trim.playing ? head : null, style: { position: "absolute", top: `${BAR_TOP - 4}px`, left: percent(looked ?? start), width: "2px", height: "20px", marginLeft: "-1px", background: "#ffffff", pointerEvents: "none" } }) : null,
        handle("start", start), handle("end", end));
}

// The buttons as they are now, each pressed by touch too; or how saving goes.
export function TrimKeys({ trim, press, percent }: any) {
    const key = (names: string[], label: string, onClick?: () => void, off = false) => h("span", {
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
    return h("div", { style: { display: "flex", alignItems: "center", flexWrap: "wrap", columnGap: "14px", rowGap: "2px", fontVariantNumeric: "tabular-nums" } },
        ...keys);
}
