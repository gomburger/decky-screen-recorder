// Layer 8: what starts and stops with the plugin. A module imports only from lower
// layers (the number at the top of each), which tests/js/imports.test.mjs keeps.

import { definePlugin } from "@decky/api";
import manifest from "@decky/manifest";
import { achievementReached, listenState, screenshotStarted, screenshotWritten } from "./backend";
import { App } from "./panel";
import { h } from "./shared";
import { addHeaderIcon, closePluginPage, freeSystemButtons, holdMenuBlur, loadRecordingSounds, steamScreenshots, unwatchDisplaySettings, watchAchievements, watchDisplaySettings, watchScreenshots } from "./steam-internals";
import { removeViewers, tidyViewers } from "./viewer";
import { HeaderIcon, PluginListIcon, busy, checkRecording, notifyHeader, stateTold, stopWatching, watchRecording } from "./watch";

var index = definePlugin(() => {
    // Heard by the plugin, not the panel: toasts come with the menu closed too.
    const stopListening = listenState(stateTold);
    // One look at load sets what counts as new, then watch only if something runs.
    checkRecording().then((s: any) => {
        if (s && busy(s)) watchRecording();
    });
    watchDisplaySettings();
    loadRecordingSounds();
    tidyViewers(true);
    // The backend adds its own of an HDR game's, in Steam's folder and by Steam's name.
    const stopScreenshots = watchScreenshots(
        () => { screenshotStarted(steamScreenshots().folder).catch(() => {}); },
        (name) => { screenshotWritten(steamScreenshots().folder, name).catch(() => {}); });
    // Always: whether a replay is saved of it is the backend's to say.
    const stopAchievements = watchAchievements(() => { achievementReached().catch(() => {}); });
    const removeHeaderIcon = addHeaderIcon(h(HeaderIcon, { key: "screen-recorder" }));
    return {
        name: manifest.name,
        content: h(App, null),
        icon: h(PluginListIcon, null),
        onDismount() {
            stopListening();
            stopWatching();
            stopScreenshots();
            stopAchievements();
            removeHeaderIcon();
            notifyHeader(null);  // gone from the header before that is drawn again
            holdMenuBlur(false);
            freeSystemButtons();
            unwatchDisplaySettings();
            removeViewers();
            closePluginPage(manifest.name);
        },
    };
});

export { index as default };
