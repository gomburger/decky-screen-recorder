// Layer 6: the log, as the backend tells it (read_log in main.py): how recent recordings
// were made and what went wrong, in words rather than the log file's lines.

import { DialogButton, Focusable, ModalRoot, showModal, staticClasses } from "@decky/ui";
import { useEffect, useState } from "react";
import { getLog } from "./backend";
import { guardOpenEcho, markModalShown } from "./focus";
import { SAVED_NOTES, durationLabel, logTime } from "./pure";
import { ERROR_COLOR, FILE_NAME, IDLE_COLOR, MODAL_TITLE, NOTE, WARN_COLOR, h, t } from "./shared";

const GOOD_COLOR = "#8bc34a";
const CSS = `
.sr-log { box-sizing: border-box; padding: 10px 12px; margin-bottom: 8px; border-radius: 4px; background: rgba(255, 255, 255, 0.05); border-left: 3px solid transparent; }
.sr-log.gpfocus { background: rgba(255, 255, 255, 0.1); }`;

// Why, in words: the log's own only where they say something not known here.
function reasonLines(reason: any): string[] {
    if (reason?.code) return [t("log.reason", { reason: t(`log.reason.${reason.code}`) })];
    return reason?.detail ? [t("log.detail", { detail: reason.detail })] : [];
}

// What a card says: the state and its color, the lines under it, and whether it is one of
// the problems. running: the newest recording has not ended yet.
export function describe(entry: any, running = false) {
    const card = (state: string, color: string, lines: string[] = []) => ({ state: t(`log.${state}`), color, lines, problem: color !== GOOD_COLOR });
    if (entry.kind === "start") return card("start", ERROR_COLOR, [...(entry.code === "start_failed" ? [] : [t(`err.${entry.code}`)]), ...reasonLines(entry.reason)]);
    const lines = (entry.problems ?? []).flatMap((problem: any) => [t(`err.${problem.code}`), ...reasonLines(problem.reason)]);
    // All these two can have is where they were saved instead (ELSEWHERE_CODES).
    if (entry.kind === "replay") return card("saved", GOOD_COLOR, lines);
    if (entry.kind === "recovered") return card("recovered", GOOD_COLOR, [t("log.recovered.note"), ...lines]);
    if (entry.kind === "recover_failed") return card("recover_failed", ERROR_COLOR, [t("log.recover_failed.note")]);
    if (entry.kind === "transfer") return card("problem", ERROR_COLOR, [t("log.transfer_failed")]);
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
    if (entry.result === "failed") return card("failed", ERROR_COLOR, lines);
    if (entry.result === "open" && !running) return card("open", WARN_COLOR, lines);
    if (fallback) return card(fallback.way === "switched" ? "switched" : "fallback", WARN_COLOR, lines);
    if (entry.result === "open") return { ...card("recording", problems.length ? WARN_COLOR : IDLE_COLOR, lines), problem: !!problems.length };
    // Sleep and FAT32's limit end a recording as they should.
    if (problems.some((problem: any) => !SAVED_NOTES.includes(problem.code))) return card("partly", WARN_COLOR, lines);
    return card("saved", GOOD_COLOR, lines);
}

function Card({ entry, shown }: any) {
    const { day, clock } = logTime(entry.time, new Date());
    const when = `${["today", "yesterday"].includes(day) ? t(`log.${day}`) : day} ${clock}`;
    const recording = entry.kind === "recording";
    const about = recording ? [`${entry.width}×${entry.height}`, `${entry.fps} FPS`,
        entry.hdr10 ? "HDR" : entry.hdr && entry.hdr !== "external_sdr" ? "HDR → SDR" : "SDR", durationLabel(entry.seconds)].filter(Boolean).join(" · ") : "";
    return h(Focusable, { className: "sr-log", focusable: true, style: { borderLeftColor: shown.color } },
        h("div", { style: { display: "flex", justifyContent: "space-between", gap: "12px", fontSize: "14px", lineHeight: "20px" } },
            h("div", { style: { color: "#fff" } }, when + (recording ? ` · ${t(`method.${entry.method}`)}` : "")),
            h("div", { style: { color: shown.color, textAlign: "right" } }, shown.state)),
        about ? h("div", { style: NOTE }, about) : null,
        entry.file ? h("div", { style: { ...FILE_NAME, color: NOTE.color } }, entry.file) : null,
        ...shown.lines.map((line: string, key: number) => h("div", { key, style: { ...NOTE, color: "#dcdedf", marginTop: key ? 0 : "4px", overflowWrap: "anywhere" } }, line)));
}

export function LogModal({ data, closeModal }: any) {
    useEffect(markModalShown, []);
    const [problems, setProblems] = useState(false);
    const entries = data?.entries ?? [];
    const newest = entries.find((entry: any) => entry.kind === "recording");
    const cards = entries.map((entry: any, key: number) => ({ key, entry, shown: describe(entry, data.recording && entry === newest) }));
    const left = problems ? cards.filter((card: any) => card.shown.problem) : cards;
    return h(ModalRoot, { closeModal },
        h("style", null, CSS),
        h("div", { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", marginBottom: "8px" } },
            h("div", { className: staticClasses.Title, style: { ...MODAL_TITLE, marginBottom: 0, paddingLeft: 0 } }, t("log")),
            entries.length ? h(Focusable, null, h(DialogButton, {
                style: { width: "auto", minWidth: "120px", height: "36px", minHeight: 0, padding: "0 14px" },
                onClick: () => setProblems(!problems),
            }, t(problems ? "log.all" : "log.problems"))) : null),
        newest ? h("div", { style: { ...NOTE, marginBottom: "10px", color: newest.fallback ? WARN_COLOR : NOTE.color } },
            t(newest.fallback ? "log.now.fallback" : "log.now.usual")) : null,
        left.length ? null : h("div", { style: NOTE }, t(entries.length ? "log.empty.problems" : "log.empty")),
        ...left.map(({ key, entry, shown }: any) => h(Card, { key, entry, shown })),
        left.length ? h("div", { style: NOTE }, t("log.kept")) : null);
}

export function openLog() {
    getLog().then((data: any) => {
        guardOpenEcho();
        showModal(h(LogModal, { data }));
    }).catch(() => {});
}
