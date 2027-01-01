// The calculations in src/pure.ts, run from the source.

import assert from "node:assert/strict";
import { test } from "node:test";
import "./support/src-hooks.mjs";

const pure = await import("../../src/pure.ts");
const { STRINGS } = await import("../../src/strings.ts");

test("protobuf varints are read across bytes", () => {
    assert.deepEqual(pure.readVarint(Uint8Array.of(0x05), 0), [5, 1]);
    assert.deepEqual(pure.readVarint(Uint8Array.of(0xff, 0xac, 0x02), 1), [300, 3]);
});

test("top-level varint fields are read, other wire types skipped", () => {
    const message = Uint8Array.of(
        0x08, 0x96, 0x01,             // field 1, varint 150
        0x11, 0, 0, 0, 0, 0, 0, 0, 0, // field 2, 64 bits
        0x1d, 0, 0, 0, 0,             // field 3, 32 bits
        0x22, 0x02, 0x08, 0x01,       // field 4, bytes
        0xb0, 0x02, 0x02,             // field 38, varint 2
    );
    const expected = { 1: 150, 38: 2 };
    assert.deepEqual(pure.readVarintFields(message), expected);
    assert.deepEqual(pure.readVarintFields(message.buffer), expected);
    assert.deepEqual(pure.readVarintFields(Buffer.from(message).toString("base64")), expected);
    // An unknown wire type ends the reading, keeping what was read.
    assert.deepEqual(pure.readVarintFields(Uint8Array.of(0x08, 0x01, 0x0b, 0x10, 0x01)), { 1: 1 });
});

test("slider values on their way win over the backend's", () => {
    const state = { prefs: { custom_mbps: 10, quality: "custom" }, preview_kbps: { 800: 1, 1080: 2 } };
    assert.equal(pure.withPendingPrefs(state, {}), state);
    assert.equal(pure.withPendingPrefs(null, { custom_mbps: 20 }), null);
    const merged = pure.withPendingPrefs(state, { custom_mbps: 20 });
    assert.equal(merged.prefs.custom_mbps, 20);
    assert.deepEqual(merged.preview_kbps, { 800: 20000, 1080: 20000 });
    assert.equal(state.prefs.custom_mbps, 10);
    // Another quality keeps the preview the backend computed.
    const preset = { ...state, prefs: { custom_mbps: 10, quality: "preset_low" } };
    assert.deepEqual(pure.withPendingPrefs(preset, { custom_mbps: 20 }).preview_kbps, { 800: 1, 1080: 2 });
});

test("text comes in the language, else English, else as its key", () => {
    assert.equal(pure.pickLang("koreana"), "ko");
    assert.equal(pure.pickLang("ko-KR"), "ko");
    assert.equal(pure.pickLang("ja"), "en");
    const strings = { en: { a: "A {n}", b: "B" }, ko: { a: "가 {n}" } };
    assert.equal(pure.translate(strings, "ko", "a", { n: 2 }), "가 2");
    assert.equal(pure.translate(strings, "ko", "b"), "B");
    assert.equal(pure.translate(strings, "ko", "c"), "c");
});

test("both languages have the same texts", () => {
    assert.deepEqual(Object.keys(STRINGS.ko).sort(), Object.keys(STRINGS.en).sort());
});

test("the list has three columns on Deck and more on wide screens", () => {
    assert.equal(pure.albumColumns(573), 3);
    assert.equal(pure.albumColumns(100), 3);
    assert.equal(pure.albumColumns(756), 4);
    assert.equal(pure.albumColumns(1044), 5);
});

test("the video box and the dialog take what the screen leaves", () => {
    assert.equal(pure.playerBoxMax(763, 12, 153), 586);
    // 586 px tall at 1500x844 is 1041.4 wide, plus the dialog's sides.
    assert.equal(pure.playerDialogWidth(586, 1500, 844, 87, 2000), 1128);
    assert.equal(pure.playerDialogWidth(586, 1500, 844, 87, 900), 900);
});

test("a full-screen video the size of the screen is drawn one pixel to one", () => {
    // Deck: Steam's page is 854x534 at 1.5 for 1280x800, one pixel over.
    assert.deepEqual(pure.pixelExactBox(1280, 800, 854, 534, 1.5),
        { left: 0, top: 0, width: 1280 / 1.5, height: 800 / 1.5 });
    // 1920x1080 at 1.28 (1500x844).
    assert.deepEqual(pure.pixelExactBox(1920, 1080, 1500, 844, 1.28),
        { left: 0, top: 0, width: 1920 / 1.28, height: 1080 / 1.28 });
    // Smaller than the screen: scaled to fill it, not left with a border.
    assert.equal(pure.pixelExactBox(1280, 800, 1500, 844, 1.28), null);
    // Larger than the screen, or no size yet: scaled to fit as before.
    assert.equal(pure.pixelExactBox(2560, 1440, 854, 534, 1.5), null);
    assert.equal(pure.pixelExactBox(0, 0, 854, 534, 1.5), null);
});

test("a text too long for its line is given a smaller size", () => {
    assert.equal(pure.fittingSize(16, 274, 0, 12), 16);
    // 318 px in 273: at 13.5 px it takes 268.3.
    assert.equal(pure.fittingSize(16, 318, 45, 12), 13.5);
    assert.equal(pure.fittingSize(16, 274, 1, 12), 15.75);
    assert.equal(pure.fittingSize(16, 600, 327, 12), 12);
    assert.equal(pure.fittingSize(16, 0, 5, 12), 16);
});

test("times, rates, sizes and names are written as shown", () => {
    assert.equal(pure.formatTime(65), "01:05");
    assert.equal(pure.formatTime(3665), "1:01:05");
    assert.equal(pure.videoLabel({ duration: 7.84, width: 2560, height: 1440, fps: 59.94 }), "2560×1440 · 60 FPS");
    assert.equal(pure.videoLabel({ width: 1280, height: 800, fps: 60, hdr: true }), "1280×800 · 60 FPS · HDR");
    assert.equal(pure.videoLabel({ duration: 2, fps: 30 }), "30 FPS");
    assert.equal(pure.videoLabel({ duration: 2 }), "");
    assert.equal(pure.videoLabel(null), "");
    assert.equal(pure.durationLabel(0), "");
    assert.equal(pure.durationLabel(65.4), "1:05");
    assert.equal(pure.durationLabel(3600), "1:00:00");
    assert.equal(pure.mbps(12345), "12.3");
    assert.equal(pure.sizeLabel(3 * 1024 ** 2), "3.0 MB");
    assert.equal(pure.sizeLabel(1.5 * 1024 ** 3), "1.5 GB");
    assert.equal(pure.basename("/home/deck/Videos/a.mp4"), "a.mp4");
    const names = { replay: "리플레이", recovered: "복구됨", recoveredReplay: "복구된 리플레이" };
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_kms.mp4" }), "2026-11-19 04:20:29 · KMS");
    assert.equal(pure.recordingLabel({ name: "other.mp4" }), "other.mp4");
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_pw_replay.mp4" }), "2026-11-19 04:20:29 · Replay PipeWire");
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_kms_replay.mp4" }, names), "2026-11-19 04:20:29 · 리플레이 KMS");
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_kms_replay.mp4" }, names, true), "2026-11-19 04:20 · 리플레이");
    // One saved after it had been interrupted, or had waited for its drive.
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_recovered.mp4" }, names), "2026-11-19 04:20:29 · 복구됨");
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_replay_recovered.mp4" }, names), "2026-11-19 04:20:29 · 복구된 리플레이");
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_replay_recovered.mp4" }, names, true), "2026-11-19 04:20 · 리플레이");
    assert.equal(pure.recordingLabel({ name: "Recording_20261119-042029_pw.mp4" }, names, true), "2026-11-19 04:20 · PipeWire");
    // A part cut out of one, and the second out of the same.
    const cut = { ...names, cut: "자름" };
    for (const [name, long, short] of [["kms_cut", "KMS · 자름", "자름"], ["kms_cut_2", "KMS · 자름 2", "자름 2"], ["pw_replay_cut", "리플레이 PipeWire · 자름", "자름"], ["replay_recovered_cut", "복구된 리플레이 · 자름", "자름"]]) {
        assert.equal(pure.recordingLabel({ name: `Recording_20261119-042029_${name}.mp4` }, cut), `2026-11-19 04:20:29 · ${long}`);
        assert.equal(pure.recordingLabel({ name: `Recording_20261119-042029_${name}.mp4` }, cut, true), `2026-11-19 04:20 · ${short}`);
    }
    // One whose name was taken: a number of its own, but in the panel's one line.
    for (const [name, long, short] of [["kms_2", "KMS (2)", "KMS"], ["pw_replay_13", "리플레이 PipeWire (13)", "리플레이"], ["recovered_2", "복구됨 (2)", "복구됨"],
        ["replay_recovered_2", "복구된 리플레이 (2)", "리플레이"], ["kms_replay_2_cut_3", "리플레이 KMS (2) · 자름 3", "자름 3"], ["kms_cut_2_2", "KMS · 자름 2 (2)", "자름 2"]]) {
        assert.equal(pure.recordingLabel({ name: `Recording_20261119-042029_${name}.mp4` }, cut), `2026-11-19 04:20:29 · ${long}`);
        assert.equal(pure.recordingLabel({ name: `Recording_20261119-042029_${name}.mp4` }, cut, true), `2026-11-19 04:20 · ${short}`);
    }
});

test("a running copy or move reads as a line; none runs, none shows", () => {
    assert.equal(pure.transferLine(null), null);
    assert.equal(pure.transferLine({ running: false, mode: "copy", total: 2, index: 2, percent: 100 }), null);
    assert.deepEqual(pure.transferLine({ running: true, mode: "copy", total: 5, index: 1, percent: 43 }),
        { key: "transfer.copy.running", values: { index: 2, total: 5, percent: 43 } });
    // The index never passes the total, between the last file and the end.
    assert.deepEqual(pure.transferLine({ running: true, mode: "move", total: 2, index: 2, percent: 100 }).values,
        { index: 2, total: 2, percent: 100 });
    for (const key of ["transfer.copy.running", "transfer.move.running"]) {
        assert.ok(STRINGS.en[key] && STRINGS.ko[key], key);
    }
});

test("the selection keeps the list's order and toggles", () => {
    const items = [{ name: "c" }, { name: "b" }, { name: "a" }];
    let selected = pure.toggleSelected(new Set(), "a");
    selected = pure.toggleSelected(selected, "c");
    assert.deepEqual(pure.selectedNames(items, selected), ["c", "a"]);
    selected = pure.toggleSelected(selected, "c");
    assert.deepEqual(pure.selectedNames(items, selected), ["a"]);
    // A name no longer in the list is left out.
    assert.deepEqual(pure.selectedNames(items.slice(0, 2), new Set(["a", "b"])), ["b"]);
});

test("the list pages 100 recordings at a time", () => {
    assert.equal(pure.pageCount(0), 1);
    assert.equal(pure.pageCount(100), 1);
    assert.equal(pure.pageCount(101), 2);
    // A page gone after deletes falls back to the last one there.
    assert.equal(pure.clampPage(2, 150), 1);
    assert.equal(pure.clampPage(-1, 150), 0);
});

test("a page is whole rows of the album's columns", () => {
    // Deck's three columns: 33 full rows, not a last card alone.
    assert.equal(pure.pageSize(3), 99);
    assert.equal(pure.pageSize(4), 100);
    assert.equal(pure.pageSize(5), 100);
    assert.equal(pure.pageSize(6), 96);
    assert.equal(pure.pageSize(7), 98);
    assert.equal(pure.pageCount(99, 99), 1);
    assert.equal(pure.pageCount(100, 99), 2);
    assert.equal(pure.clampPage(5, 200, 99), 2);
});

test("Select All takes the page, or takes it out when all of it is in", () => {
    const other = new Set(["x"]);
    let selected = pure.togglePage(other, ["a", "b"]);
    assert.deepEqual([...selected].sort(), ["a", "b", "x"]);
    selected = pure.togglePage(selected, ["a", "b"]);
    assert.deepEqual([...selected], ["x"]);
    assert.deepEqual([...pure.togglePage(new Set(["a"]), ["a", "b"])].sort(), ["a", "b"]);
});

test("a damaged stretch is skipped further each time it fails again", () => {
    let skip = pure.skipPast(62.13, 130, null);
    assert.deepEqual(skip, { target: 63.13, tries: 1 });
    for (const target of [65.13, 69.13, 77.13]) {
        skip = pure.skipPast(skip.target, 130, skip);
        assert.ok(Math.abs(skip.target - target) < 1e-9, `${skip.target}`);
    }
    assert.equal(pure.skipPast(skip.target, 130, skip).tries, 5);
    assert.equal(pure.skipPast(93.13, 130, { target: 93.13, tries: 5 }), null);
    // Played well past the last skip: a new damaged spot starts over at 1 s.
    assert.deepEqual(pure.skipPast(100, 130, skip), { target: 101, tries: 1 });
    // No skipping past the end.
    assert.equal(pure.skipPast(129.5, 130, null), null);
    assert.equal(pure.skipPast(10, NaN, null), null);
});

test("the pinned tabs' names fold as far as the panel scrolls past where they were pinned", () => {
    assert.equal(pure.tabsFold(100, 120, 18), 0);
    assert.equal(pure.tabsFold(120, 120, 18), 0);
    assert.equal(pure.tabsFold(129, 120, 18), 0.5);
    assert.equal(pure.tabsFold(138, 120, 18), 1);
    assert.equal(pure.tabsFold(900, 120, 18), 1);
});

test("a page too short to pin the tabs gets room under it, and only what is missing", () => {
    // The Saved tab: 59 px to scroll, 138 needed (the tabs at 120, their names 18).
    assert.equal(pure.pageRoom(138, 559, 500, 0), 79);
    // With that room in, it stays as it is rather than growing.
    assert.equal(pure.pageRoom(138, 559 + 79, 500, 79), 79);
    // A long page needs none, and gives back what it had.
    assert.equal(pure.pageRoom(138, 1400, 500, 0), 0);
    assert.equal(pure.pageRoom(138, 1400 + 79, 500, 79), 0);
    // Fractions of a pixel round up, so the names fold all the way.
    assert.equal(pure.pageRoom(138.4, 559, 500, 0), 80);
});

test("the pinned record card folds pixel for pixel as the panel scrolls", () => {
    assert.deepEqual([-3, 0, 11, 22, 200].map((top) => pure.cardFold(top, 64, 42)), [
        { fold: 0, height: 64 }, { fold: 0, height: 64 }, { fold: 0.5, height: 53 }, { fold: 1, height: 42 }, { fold: 1, height: 42 }]);
    // Nothing to fold: it stays as it is.
    assert.deepEqual(pure.cardFold(50, 42, 42), { fold: 0, height: 42 });
});

test("a length is in words", () => {
    const text = (seconds) => { const { key, values } = pure.lengthText(seconds); return [key, values.m, values.s]; };
    assert.deepEqual([30, 60, 90, 169].map((seconds) => text(seconds)), [["length.s", 0, 30], ["length.m", 1, 0], ["length.ms", 1, 30], ["length.ms", 2, 49]]);
});

test("about how much", () => {
    assert.deepEqual([46.2 * 1024 ** 2, 999.4 * 1024 ** 2, 5.5 * 1024 ** 3].map((bytes) => Object.values(pure.aboutSize(bytes)).join(" ")), ["46 MB", "999 MB", "5.5 GB"]);
});

const words = (parts) => parts.map(({ text, bold }) => (bold ? `<${text}>` : text)).join("");
const told = (blocks) => blocks.map((block) => (block.kind === "table" ? block.rows.map((row) => row.map(words))
    : block.kind === "image" ? [block.url, block.alt] : `${block.kind}${block.deep ? "2" : ""}: ${words(block.parts)}`));

test("a release's notes are shown in one language", () => {
    const notes = '[한국어](#korean)\n\n1.2.0 is out.\n\n---\n\nMore.\n\n---\n\n<a name="korean"></a>\n\n1.2.0이 나왔습니다.\n';
    assert.equal(pure.notesIn(notes, "en").trim(), "1.2.0 is out.\n\n---\n\nMore.");
    assert.equal(pure.notesIn(notes, "ko").trim(), "1.2.0이 나왔습니다.");
    // Written in one only: all of them.
    for (const lang of ["en", "ko"]) assert.equal(pure.notesIn("## Fixes\n- One", lang), "## Fixes\n- One");
});

test("notes are read by the line", () => {
    assert.deepEqual(told(pure.parseNotes([
        "## New Features", "", "- **Replay:** Saves the `last` 20\\~30 seconds, see the [README](https://a.b/c#d)", "  - **Saving:** Press **Save**", "* Star",
        "Plain text", "---", "| A | B |", "|---|:-:|", "| one | **two** |", "after", "| C |",
    ].join("\n"))), [
        "heading: New Features", "item: <Replay:> Saves the last 20~30 seconds, see the README", "item2: <Saving:> Press <Save>", "item: Star",
        "text: Plain text", [["A", "B"], ["one", "<two>"]], "text: after", [["C"]],
    ]);
    assert.deepEqual(pure.parseNotes(""), []);
    // HTML is not shown, not even as text, whatever is in it.
    assert.deepEqual(told(pure.parseNotes('<picture>\n  <source srcset="a">\n  <img src="b" onerror="c()" alt="d">\n</picture>\nx<script>y</script>')), ["text: xy"]);
});

test("pictures come only from this plugin's releases", () => {
    const at = "https://raw.githubusercontent.com/gomburger/decky-screen-recorder/";
    const images = (url) => told(pure.parseNotes(`before\n![Summary](${url})`)).slice(1);
    assert.deepEqual(images(`${at}v1.3.0/docs/release-1.3.0-ko.png`), [[`${at}v1.3.0/docs/release-1.3.0-ko.png`, "Summary"]]);
    for (const url of [`${at}main/a.png`, `${at}v1.3.0/../../../other/a.png`, `${at}v1.3.0/a.png?b`, "http://raw.githubusercontent.com/gomburger/decky-screen-recorder/v1/a.png",
        "https://raw.githubusercontent.com/other/decky-screen-recorder/v1.3.0/a.png", "https://a.b/c.png", "javascript:a"]) assert.deepEqual(images(url), [], url);
});

// Keyframes every 2 s, as main.trim_points tells them, of 10.3 s.
const cutOf = (more) => ({ keys: [0, 2, 4, 6, 8, 10], duration: 10.3, start: 0, end: 10.3, side: "start", ...more });

test("the start moves from keyframe to keyframe, short of the end", () => {
    assert.deepEqual(pure.moveCut(cutOf(), 0.001), { start: 2 });
    assert.deepEqual(pure.moveCut(cutOf({ start: 4 }), -0.001), { start: 2 });
    assert.deepEqual(pure.moveCut(cutOf(), -0.001), { start: 0 });
    // Further at once, held down.
    assert.deepEqual(pure.moveCut(cutOf(), 5), { start: 6 });
    assert.deepEqual(pure.moveCut(cutOf({ start: 8 }), -5), { start: 2 });
    // At least half a second is left, so 10 s is no start here, and 4 s neither.
    assert.deepEqual(pure.moveCut(cutOf({ start: 8 }), 0.001), { start: 8 });
    assert.deepEqual(pure.moveCut(cutOf({ start: 2, end: 4.4 }), 60), { start: 2 });
    assert.deepEqual(pure.moveCut(cutOf({ start: 2, end: 4.5 }), 60), { start: 4 });
});

test("the end moves by half seconds, to the very end and not past the start", () => {
    const end = (more) => cutOf({ side: "end", ...more });
    assert.deepEqual(pure.moveCut(end(), -0.001), { end: 10 });
    assert.deepEqual(pure.moveCut(end({ end: 10 }), -0.001), { end: 9.5 });
    assert.deepEqual(pure.moveCut(end({ end: 10 }), 0.001), { end: 10.3 });
    assert.deepEqual(pure.moveCut(end({ end: 9 }), -3), { end: 6 });
    assert.deepEqual(pure.moveCut(end({ start: 8, end: 9 }), -3), { end: 8.5 });
});

test("a handle dragged goes to the nearest place there is", () => {
    assert.deepEqual(pure.setCut(cutOf(), 4.9), { start: 4 });
    assert.deepEqual(pure.setCut(cutOf(), 5.1), { start: 6 });
    assert.deepEqual(pure.setCut(cutOf(), 99), { start: 8 });
    assert.deepEqual(pure.setCut(cutOf(), -1), { start: 0 });
    assert.deepEqual(pure.setCut(cutOf({ side: "end" }), 6.7), { end: 6.5 });
    assert.deepEqual(pure.setCut(cutOf({ side: "end" }), 10.2), { end: 10.3 });
    assert.deepEqual(pure.setCut(cutOf({ side: "end", start: 4 }), 1), { end: 4.5 });
    // The nearer one is taken, also where both are at the same end.
    assert.deepEqual([3, 7, 0, 10.3].map((at) => pure.cutSide(cutOf({ start: 2, end: 8 }), at)), ["start", "end", "start", "end"]);
});

test("a cut's times are told to a tenth", () => {
    assert.deepEqual([0, 9.96, 88, 3599.96, 3725.5].map(pure.trimTime), ["0:00.0", "0:10.0", "1:28.0", "1:00:00.0", "1:02:05.5"]);
    assert.ok(pure.isWhole(cutOf()) && !pure.isWhole(cutOf({ start: 2 })) && !pure.isWhole(cutOf({ end: 10 })));
});

test("the line of a cut under way", () => {
    assert.deepEqual(pure.transferLine({ running: true, mode: "trim", index: 0, total: 1, percent: 40 }), { key: "transfer.trim.running", values: { index: 1, total: 1, percent: 40 } });
});
