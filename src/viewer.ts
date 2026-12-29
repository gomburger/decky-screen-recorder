// Layer 5: an HDR recording in HDR, in a window of its own (viewer.py), which Steam runs
// as it does a game: for a shortcut, which is made once and stays, hidden.

import { toaster } from "@decky/api";
import { startViewer, viewerEnded } from "./backend";
import { t } from "./shared";
import { addShortcut, hasShortcut, hideShortcut, removeShortcut, runShortcut, shortcutHidden, shortcutRuns } from "./steam-internals";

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

function keptShortcuts(): number[] {
    try {
        return [].concat(JSON.parse(localStorage.getItem(KEPT) || "[]"));
    }
    catch {
        return [];
    }
}

function keepShortcuts(apps: number[]) {
    if (apps.length) localStorage.setItem(KEPT, JSON.stringify(apps));
    else localStorage.removeItem(KEPT);
}

// Takes out of the library all but the one being watched, or else a hidden one for the next,
// and those that are not to be yet (removeShortcut) after a while: Steam may take one for
// running a moment longer. loading: as the plugin loads, when Steam may not know yet what is
// hidden, so that the others go at the last try.
export function tidyViewers(loading = false, tries = TRIES) {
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
    if (tries > 1 && left.some((app) => app !== stays)) setTimeout(() => tidyViewers(loading, tries - 1), STILL_RUNS_MS);
}

// As the plugin goes, for good or for another version: none is left behind.
export function removeViewers() {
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
export async function watchInHdr(name: string, at: number, close: () => void): Promise<{ name: string; error: string } | null> {
    if (watching) return null;
    watching = true;
    let closed = false;
    let ended = { name, error: "" };
    try {
        const app = await viewerShortcut();
        const command = await startViewer(name, at, app, words());
        if (!command) throw new Error("not possible here");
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
    if (ended.error) toaster?.toast?.({ title: t("watch_hdr"), body: t("watch_hdr.failed") });
    return closed ? ended : null;
}
