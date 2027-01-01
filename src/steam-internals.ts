// Layer 3: where the plugin reaches into Steam beyond Decky's public API, and what
// happens when a Steam update breaks each: the place to look first after one.
// Functions named without a module are here.
//
// SteamClient and Steam's globals
// - SteamClient.System.RegisterForSettingsChanges, with protobuf field 38
//   (display_colorgamut_labelset) read by hand (watchDisplaySettings): nothing is
//   reported, and the backend picks Native from the display's EDID, else the Deck model.
// - LocalizationManager.m_rgLocalesToUse (steamLocale): the browser's language, else English.
// - settingsStore.m_ClientSettings.gamescope_hdr_enabled (steamHdrEnabled, panel.ts):
//   the HDR brightness options show with Steam's HDR off too, as before.
// - Navigation.Navigate("/settings/gamerecording"), CloseSideMenus
//   (openSteamRecordingSettings, panel.ts, watch.ts, test-pattern.ts):
//   the page does not open, or the Quick Access menu stays open.
// - settingsStore.m_ClientSettings.gamerecording_background_mode (steamRecordingOff):
//   STEAM + A is warned about with Steam's own recording off too.
// - settingsStore.m_ClientSettings.save_uncompressed_screenshots and screenshots_path
//   (steamScreenshots), and the function that sets one of Steam's settings, found with
//   DFL.findVar by the SteamClient.Settings.SetSetting in it (setSteamSetting): the
//   panel does not show the options for screenshots.
// - SteamClient.GameSessions.RegisterForScreenshotNotification (watchScreenshots): the
//   choice for HDR games' screenshots does not show, and none are saved.
// - SteamClient.GameSessions.RegisterForAchievementNotification (watchAchievements): the
//   toggle for them does not show, and no replay is saved of one.
// - The store behind Steam's menus' background blur (SetForceSuppressBlur), a variable
//   inside one of Steam's modules, found with DFL.findVar (holdMenuBlur): the game is
//   blurred behind the Steam menu on Deck's screen, so gamescope composites meanwhile
//   and the recording goes on as the colors option says.
// - /sounds/recording_start.wav, recording_stop.wav and recording_highlight.wav on
//   steamloopback.host (playRecordingSound): recordings start and stop, and the replay is
//   saved, in silence.
// - SteamUIStore.GamepadUIAudio.PlayNavSound (playTabSound): L1 and R1 change the
//   panel's tab in silence.
// - SteamClient.Input's RegisterForControllerAnalogInputMessages, and
//   EnableControllerAnalogInputMessages, which Steam's own keyboard turns on and off
//   (onStickScroll): the right stick does not scroll the release notes.
// - The header's component, found with DFL.findVar by its quickAccessHeader prop, the
//   battery in what it draws, by its neverShowBatteryPercent, and React's fibers of the
//   headers already up (addHeaderIcon): no recording icon in the header.
// - FocusNavController.m_rgGamepadInputSources, and OnSystemButtonPress of the one that
//   hears STEAM and Quick Access (holdSystemButtons): a recording shortcut with STEAM
//   in it also opens the Steam menu.
// - SteamUIStore.RunningApps (shortcutRuns), and the main window's m_history and
//   Navigation.NavigateBack (runShortcut): a shortcut still running is not waited for, or
//   the library's page of the HDR player's shortcut is there once it is closed.
// - Navigation.NavigateToExternalWeb (update.ts): the release's page does not open.
// - SteamClient.Apps' shortcuts (AddShortcut, SetShortcut..., RegisterForAppDetails, RunGame,
//   RemoveShortcut), GameSessions.RegisterForAppLifetimeNotifications and appStore
//   (addShortcut, runShortcut, removeShortcut): an HDR recording is not shown in HDR, which
//   a toast tells, or its shortcut stays in the library.
// - collectionStore.SetAppsAsHidden and BIsHidden (hideShortcut): its shortcut is made for
//   each one watched, and removed again after.
// - /steaminputglyphs/*.svg on steamloopback.host (ButtonGlyph in shared.ts): the
//   shortcut's buttons, and L1 and R1 beside the panel's tabs, show by name.
//
// Steam's focus and React internals
// - The __reactFiber$ key down to the context that holds an element's navigation node,
//   and its BTakeFocus (takeSteamFocus): a plain browser focus, which Steam follows
//   only where the browser did not have it there already.
//
// Steam's DOM
// - The dialog around the player and the list: its scrolling ancestor and the
//   DialogContent class, 660 px wide (fitPlayerDialog, fitDialogHeight,
//   narrowDialog): Steam's own size and padding, and half the screen for the release notes.
// - .deckyFilePicker and .Panel in Decky's folder picker (fitFilePicker): the picker
//   keeps its height, and on Deck's screen its top and bottom may be cut off.
// - findSP()'s page (guardOpenEcho in focus.ts; panel.ts; test-pattern.ts;
//   fitFilePicker): none, and echoed presses are not dropped, the picker is not
//   resized, and the test pattern is drawn in this plugin's own window.
// - vgp_onok and vgp_oncancel DOM events (guardOpenEcho, dropEchoedBack in focus.ts):
//   an echoed A may choose in a menu just opened, an echoed B may leave the panel.
// - What a slider is made of, [role="slider"], .SliderControl, .SliderTrack and .SliderHandle
//   (STORE_STYLE in replay.ts), and a dropdown's button, [role="combobox"] (MENU_STYLE in
//   panel.ts): the storage slider has no colors, and dropdowns look as Steam's own.
// - The vgp_onbuttondown DOM event on the panel (useTab in tabs.ts): L1 and R1 do not
//   change its tab.
// - The vgp_ DOM events on a modal's page (holdGamepad): the buttons pressed to choose
//   the shortcut also work in its modal.
// - visibilitychange on that page (focusOnceShown in focus.ts, panel.ts): focus is not
//   handed back after a menu, and the record button's guard counts from mount only.
// - The Quick Access scroller, found by its overflow style, and .gpfocus
//   (findScroller, resetPanelScroll in focus.ts; panel.ts): the panel may open
//   scrolled, and the record card and the tabs are not pinned or folded.
//
// Decky beyond @decky/api
// - DeckyBackend.call("utilities/install_plugin") (installThroughDecky), what Decky's own
//   store calls: the new version's zip goes to the Downloads folder to be installed by hand.
// - DeckyPluginLoader.deckyState's activePlugin and closeActivePlugin (closePluginPage):
//   after an update the panel stays as the old version drew it until Back is pressed.
//
// @decky/ui props its types do not list
// - Focusable's onButtonUp (trim.ts): L1 or R1 pressed once goes on to the recording's end.
// - Focusable's scrollIntoViewWhenChildFocused and fnScrollIntoViewHandler (TopGroup
//   in focus.ts): Steam's own scrolling, which may leave the status card cut off.

import { Navigation, findSP, getReactRoot } from "@decky/ui";
import { Fragment, createElement } from "react";
import { setColorLabelset } from "./backend";
import { playerBoxMax, playerDialogWidth, readVarintFields } from "./pure";

// The sounds of Steam's own recording, loaded with the plugin so that a press is
// answered at once (loadRecordingSounds).
const sounds: Record<string, HTMLAudioElement> = {};

export function loadRecordingSounds() {
    for (const name of ["start", "stop", "highlight"]) {
        sounds[name] = new Audio(`https://steamloopback.host/sounds/recording_${name}.wav`);
        sounds[name].preload = "auto";
    }
}

export function playRecordingSound(name: "start" | "stop" | "highlight") {
    const sound = sounds[name];
    if (!sound) return;
    sound.currentTime = 0;
    sound.play().catch(() => {});
}

// The sound of Steam's own tabs as L1 or R1 changes them, or finds no more that way;
// Steam plays none with its interface sounds off. By ESteamUISound's numbers.
export function playTabSound(changed: boolean) {
    try {
        window.SteamUIStore?.GamepadUIAudio?.PlayNavSound?.(changed ? 20 : 25);
    }
    catch {
        // Steam changed: no sound.
    }
}

// The right stick, until the function this returns is called: moved is told how far it
// scrolls since the last time, down as more than 0, by Steam's count (about 4500 a second
// pushed all the way). Steam tells how far in all, some 500 times a second, and only while
// it is asked to; that goes on changing untold while the stick is let go. Steam counts who
// asks, and tells below 0 too: each true needs its one false, and no more.
const STICK_SCROLL = 47;  // GAMEPAD_ANALOG_SCROLL
const STICK_LET_GO_MS = 100;
export function onStickScroll(moved: (by: number) => void): () => void {
    let registration: any, from: number, heard = 0, by: number;
    try {
        const input = SteamClient.Input;
        registration = input.RegisterForControllerAnalogInputMessages((pad: number, what: number, _down: boolean, _x: number, y: number) => {
            if (what !== STICK_SCROLL) return;
            const now = Date.now();
            if (pad === by && now - heard < STICK_LET_GO_MS) moved(y - from);
            [by, from, heard] = [pad, y, now];
        });
        input.EnableControllerAnalogInputMessages(true);
        return () => {
            registration.unregister();
            input.EnableControllerAnalogInputMessages(false);
        };
    }
    catch {
        // Steam changed: the stick does nothing.
        registration?.unregister();
        return () => {};
    }
}

// Decky's window for installing a plugin: asks, takes the old version out and puts this
// one in, checking its hash. Fails where Decky cannot be asked. 2: as an update.
const DECKY_UPDATE = 2;
export async function installThroughDecky({ path, name, version, sha256 }: any): Promise<void> {
    await window.DeckyBackend.call("utilities/install_plugin", `file://${path}`, name, version, sha256, DECKY_UPDATE);
}

// Back to Decky's plugin list, if the page that is open is this plugin's: Decky goes on
// showing the one of the version that was taken out.
export function closePluginPage(name: string) {
    try {
        const state = window.DeckyPluginLoader?.deckyState;
        if (state?.publicState().activePlugin?.name === name) state.closeActivePlugin();
    }
    catch {
        // Decky changed: the page stays until it is left.
    }
}

export function steamLocale(): string {
    return window.LocalizationManager?.m_rgLocalesToUse?.[0] || navigator.language || "en";
}

// Steam's "Enable HDR" toggle in the display settings; undefined when unreadable.
export function steamHdrEnabled(): boolean | undefined {
    const value = window.settingsStore?.m_ClientSettings?.gamescope_hdr_enabled;
    return typeof value === "boolean" ? value : undefined;
}

// Whether Steam's own recording is off, when its shortcut does nothing; false too when
// that cannot be read.
export function steamRecordingOff(): boolean {
    return window.settingsStore?.m_ClientSettings?.gamerecording_background_mode === 0;
}

// Steam's own options for screenshots that its settings leave out in game mode: whether a
// copy of each goes to a folder, and that folder ("" where it cannot be read).
export function steamScreenshots(): { copies: boolean | undefined; folder: string } {
    const { save_uncompressed_screenshots: copies, screenshots_path: folder } = window.settingsStore?.m_ClientSettings ?? {};
    return { copies: typeof copies === "boolean" ? copies : undefined, folder: typeof folder === "string" ? folder : "" };
}

// Steam's (name, value), which its settings pages use; null where there is none. Looked
// for once: among all that Steam has, that takes some milliseconds.
let settingSetter: ((name: string, value: any) => Promise<any>) | null | undefined;

function steamSetter() {
    if (settingSetter === undefined) {
        try {
            settingSetter = window.DFL?.findVar?.((value: any) => typeof value === "function" && value.length === 2
                && Function.prototype.toString.call(value).includes("SteamClient.Settings.SetSetting(")) ?? null;
        }
        catch {
            settingSetter = null;
        }
    }
    return settingSetter;
}

export const canSetSteamSettings = () => !!steamSetter();

// Resolves once settingsStore has it.
export async function setSteamSetting(name: "save_uncompressed_screenshots" | "screenshots_path", value: any) {
    await steamSetter()?.(name, value);
}

export const screenshotsHeard = () => typeof window.SteamClient?.GameSessions?.RegisterForScreenshotNotification === "function";

// Each screenshot Steam takes, until the function this returns is called: begun as it
// starts, written once it is saved, with the name its copy in the folder has.
export function watchScreenshots(begun: () => void, written: (name: string) => void): () => void {
    if (!screenshotsHeard()) return () => {};
    const registration = SteamClient.GameSessions.RegisterForScreenshotNotification((told: any) => {
        if (told?.strOperation === "started") begun();
        else if (told?.strOperation === "written") {
            const { strGameID: game, strUrl: url } = told.details ?? {};
            written(`${game}_${String(url).split("?")[0].split("/").pop()}`);
        }
    });
    return () => registration?.unregister?.();
}

export const achievementsHeard = () => typeof window.SteamClient?.GameSessions?.RegisterForAchievementNotification === "function";

// Each achievement reached in a game, until the function this returns is called. Steam
// tells of progress toward one the same way, not achieved yet.
export function watchAchievements(reached: () => void): () => void {
    if (!achievementsHeard()) return () => {};
    const registration = SteamClient.GameSessions.RegisterForAchievementNotification((told: any) => {
        if (told?.unAppID && told.achievement?.bAchieved) reached();
    });
    return () => registration?.unregister?.();
}

export function openSteamRecordingSettings() {
    Navigation?.CloseSideMenus?.();
    Navigation?.Navigate?.("/settings/gamerecording");
}

// Keep the controls from this page, until the function it returns is called.
const GAMEPAD_EVENTS = ["vgp_onbuttondown", "vgp_onbuttonup", "vgp_onok", "vgp_oncancel"];

export function holdGamepad(page: Document): () => void {
    const drop = (event: Event) => {
        event.stopPropagation();
        event.preventDefault();
    };
    GAMEPAD_EVENTS.forEach((name) => page.addEventListener(name, drop, true));
    return () => GAMEPAD_EVENTS.forEach((name) => page.removeEventListener(name, drop, true));
}

// Give focus the way the controller would, through the navigation node Steam keeps
// for the element, which its Focusable hands down as a context. Steam hears of a
// browser focus only as it changes: where the two had come apart, L1 and R1 showed
// the next tab and left the focus on the last one (2026-12-15).
const NODE_LEVELS = 30;
const FOCUS_FROM_APPLICATION = 2;

export function takeSteamFocus(element: any) {
    const target = element?.querySelector?.("button, [tabindex]") ?? element;
    if (!target) return;
    const fiberKey = Object.keys(target).find((key) => key.startsWith("__reactFiber$"));
    for (let fiber = fiberKey ? target[fiberKey] : null, level = 0; fiber && level < NODE_LEVELS; fiber = fiber.return, level++) {
        const node = fiber.memoizedProps?.value;
        if (typeof node?.BTakeFocus !== "function") continue;
        if (node.BTakeFocus(FOCUS_FROM_APPLICATION)) return;
        break;
    }
    target.focus?.();
}

const SHORTCUT_SET_MS = 1000;

// A shortcut in Steam's library that runs nothing yet; its app id.
export async function addShortcut(name: string): Promise<number> {
    const app = Number(await SteamClient.Apps.AddShortcut(name, "/usr/bin/true", "", ""));
    if (!app) throw new Error("Steam made no shortcut");
    SteamClient.Apps.SetShortcutName(app, name);
    // Until then it cannot be hidden, nor told from another's.
    for (const until = Date.now() + SHORTCUT_SET_MS; !hasShortcut(app, name) && Date.now() < until;)
        await new Promise((done) => setTimeout(done, 20));
    return app;
}

// Whether the library has it. Only one of that name: the id may be another's by now.
export function hasShortcut(app: number, name: string): boolean {
    return window.appStore?.GetAppOverviewByAppID?.(app)?.display_name === name;
}

export function shortcutRuns(app: number): boolean {
    return !!window.SteamUIStore?.RunningApps?.some?.((running: any) => running.appid === app);
}

// Into the library's Hidden, and so out of Home's recent games too. Steam keeps that on this
// device alone, as for any shortcut.
export function hideShortcut(app: number) {
    try {
        if (!shortcutHidden(app)) window.collectionStore?.SetAppsAsHidden?.([app], true);
    }
    catch {
        // It runs all the same, and is not kept.
    }
}

export function shortcutHidden(app: number): boolean {
    return window.collectionStore?.BIsHidden?.(app) === true;
}

// Takes it out again; false where that is for later, as Steam does not know it yet or it
// still runs.
export function removeShortcut(app: number, name: string): boolean {
    if (!window.appStore?.GetAppOverviewByAppID?.(app) || shortcutRuns(app)) return false;
    if (hasShortcut(app, name)) {
        // Steam would keep its number in there.
        if (shortcutHidden(app)) window.collectionStore.SetAppsAsHidden([app], false);
        SteamClient.Apps.RemoveShortcut(app);
    }
    return true;
}

const SHORTCUT_START_MS = 15000;

// Runs a command as that shortcut, and resolves once it has ended. starting: called right
// before. Steam goes to the shortcut's page to run it, which is left as soon as it is there:
// it would come up afterwards, or once a game under this ends.
export async function runShortcut(app: number, name: string, exe: string, options: string, starting: () => void) {
    let details: any = null;
    await new Promise<void>((done) => {
        const timer = setTimeout(done, SHORTCUT_SET_MS);
        details = SteamClient.Apps.RegisterForAppDetails(app, (now: any) => {
            if (now?.strShortcutLaunchOptions !== options || now.strDisplayName !== name) return;
            clearTimeout(timer);
            done();
        });
        SteamClient.Apps.SetShortcutExe(app, `"${exe}"`);
        SteamClient.Apps.SetShortcutLaunchOptions(app, options);
    });
    details?.unregister?.();
    const game = String((BigInt(app) << 32n) | 0x02000000n);
    let sessions: any = null;
    let leaving: any = 0;
    const leave = () => {
        const page = window.SteamUIStore?.WindowStore?.GamepadUIMainWindowInstance?.m_history?.location?.pathname;
        if (!page?.startsWith?.(`/library/app/${app}`)) return;
        clearInterval(leaving);
        Navigation?.NavigateBack?.();
    };
    try {
        await new Promise<void>((done, fail) => {
            const timer = setTimeout(() => {
                SteamClient.Apps.TerminateApp(game, false);
                fail(new Error("Steam did not start it"));
            }, SHORTCUT_START_MS);
            sessions = SteamClient.GameSessions.RegisterForAppLifetimeNotifications((told: any) => {
                if (told?.unAppID !== app) return;
                clearTimeout(timer);
                if (!told.bRunning) done();
            });
            starting();
            leaving = setInterval(leave, 20);
            SteamClient.Apps.RunGame(game, "", -1, 100);
        });
    }
    finally {
        sessions?.unregister?.();
        clearInterval(leaving);
        leave();
    }
}

// Decky's folder picker is taller than game mode's screen (file list fixed at
// 320 px, 560 px in all for 534): the path bar and "use this folder" were cut off.
// While it is open from here, drop the modal's outer padding and shorten the list
// by what still overflows (measured 2026-11-19: list 210 px, nothing cut off).
const PICKER_FIT_ID = "screen-recorder-fit-list";
// An attribute, not a class: Steam rewrites the list's class when focus enters
// it ("gpfocuswithin"), which dropped a class and let the window grow again.
const PICKER_FIT_ATTR = "data-screen-recorder-fit";
const PICKER_WAIT_MS = 3000;

export function fitFilePicker(promise: any) {
    const page: any = findSP?.()?.window?.document;
    if (!page) return promise;
    const started = Date.now();
    const timer = setInterval(() => {
        const picker = page.querySelector(".deckyFilePicker");
        const list = picker && [...picker.querySelectorAll(".Panel")]
            .find((element: any) => page.defaultView.getComputedStyle(element).overflowY === "scroll");
        if (!list) {
            if (Date.now() - started > PICKER_WAIT_MS) clearInterval(timer);
            return;
        }
        clearInterval(timer);
        let scroller = picker;
        while (scroller && page.defaultView.getComputedStyle(scroller).overflowY !== "auto") scroller = scroller.parentElement;
        if (!scroller) return;
        scroller.style.paddingTop = "0px";
        scroller.style.paddingBottom = "0px";
        const over = scroller.scrollHeight - scroller.clientHeight;
        if (over <= 0) return;
        // !important wins over the list's own inline height (60vh).
        let style = page.getElementById(PICKER_FIT_ID);
        if (!style) {
            style = page.createElement("style");
            style.id = PICKER_FIT_ID;
            page.head.appendChild(style);
        }
        const height = Math.max(Math.floor(list.getBoundingClientRect().height - over - 2), 120);
        style.textContent = `[${PICKER_FIT_ATTR}] { height: ${height}px !important; }`;
        list.setAttribute(PICKER_FIT_ATTR, "");
    }, 100);
    const stop = () => clearInterval(timer);
    return promise.finally ? promise.finally(stop) : promise;
}

// Space kept between the player dialog and Steam's top and bottom bars.
const PLAYER_GAP = 12;
// And within the player's dialog above and below, where Steam leaves 24 px: the video has the rest.
const PLAYER_PADDING = 12;
// Height of the player's dialog outside its video box, as the player last
// measured it (95 px on Deck, about 12 more at 1500x844). The album takes the player's width
// from it, so both are as wide even before the player has opened.
let playerFrame = 107;

// A short modal (the player's options, the drives, the shortcut's) narrower than Steam's 660 px, until the
// function it returns puts the width back.
export function narrowDialog(inner: any, width: number) {
    let dialog = inner;
    while (dialog && !dialog.classList?.contains("DialogContent")) dialog = dialog.parentElement;
    if (!dialog) return undefined;
    const saved = dialog.style.width;
    dialog.style.width = `${width}px`;
    return () => { dialog.style.width = saved; };
}

// Steam's dialog is 660 px wide whatever the screen, which left a tall, narrow
// video box on wide, low-scale screens (1500x844 at 1920x1080: a 573x623 box).
// Widens the dialog holding `inner` until a video box can take the full height
// between Steam's bars at the screen's shape, within the scroller; never
// narrows it. Also brings the dialog to PLAYER_GAP from the bars: Steam pads its
// scroller by 24 px top and bottom, which kept the box 48 px short on Deck.
// `frameOf(dialog)` measures the dialog outside the video box; without it, the
// player's last measure is used. Returns the box's height and an undo, or null.
// Called from a layout effect, so the wider dialog is the first one painted.
// Fitted again, and told to `onFit`, whenever the scroller's height changes: opened
// over a game, the dialog comes before Steam's bottom bar, and the scroller was 534 px
// tall when measured and 492 px once the bar was in (measured 2026-12-15), which left
// the player 42 px too tall and its bottom under the bar.
export function fitPlayerDialog(inner: any, frameOf?: (dialog: any) => number, onFit?: (box: number) => void) {
    let scroller = inner;
    while (scroller && scroller.ownerDocument.defaultView.getComputedStyle(scroller).overflowY !== "auto") {
        scroller = scroller.parentElement;
    }
    if (!scroller) return null;
    let dialog = inner;
    while (dialog && dialog !== scroller && !dialog.classList.contains("DialogContent")) {
        dialog = dialog.parentElement;
    }
    const saved = [scroller.style.paddingTop, scroller.style.paddingBottom];
    scroller.style.paddingTop = `${PLAYER_GAP}px`;
    scroller.style.paddingBottom = `${PLAYER_GAP}px`;
    const savedWidth = dialog && dialog !== scroller ? dialog.style.width : null;
    const savedPadding = savedWidth !== null && frameOf ? [dialog.style.paddingTop, dialog.style.paddingBottom] : null;
    if (savedPadding) dialog.style.paddingTop = dialog.style.paddingBottom = `${PLAYER_PADDING}px`;
    const view = scroller.ownerDocument.defaultView;
    let height = -1;
    const fit = () => {
        height = scroller.clientHeight;
        if (savedWidth === null) return 0;
        // From Steam's own width each time, so a shorter scroller narrows it again.
        dialog.style.width = savedWidth;
        // offset sizes: unaffected by the dialog's opening animation, if any.
        const frame = frameOf ? frameOf(dialog) : playerFrame;
        if (frameOf) playerFrame = frame;
        // The scroller spans the space between Steam's bars. A fixed share of
        // the screen let the dialog run 13 px under the bottom bar at 1500x844.
        const box = playerBoxMax(height, PLAYER_GAP, frame);
        const style = view.getComputedStyle(scroller);
        const room = scroller.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const now = dialog.offsetWidth;
        const sides = now - inner.offsetWidth;
        const width = playerDialogWidth(box, view.innerWidth, view.innerHeight, sides, room);
        if (width > now) dialog.style.width = `${width}px`;
        return box;
    };
    const box = fit();
    // Only a change of height: a width set here must not set it off again.
    const Observer = view.ResizeObserver;
    const observer = onFit && Observer ? new Observer(() => {
        if (scroller.clientHeight !== height) onFit(fit());
    }) : null;
    observer?.observe(scroller);
    return {
        box,
        restore: () => {
            observer?.disconnect();
            [scroller.style.paddingTop, scroller.style.paddingBottom] = saved;
            if (savedWidth !== null) dialog.style.width = savedWidth;
            if (savedPadding) [dialog.style.paddingTop, dialog.style.paddingBottom] = savedPadding;
        },
    };
}

// Lets `part`, which scrolls, be as tall as makes its dialog the height of the player's,
// and keeps it so while the rest of the dialog or the scroller changes, until the function
// it returns is called.
export function fitDialogHeight(part: any): (() => void) | undefined {
    const dialog = part.closest(".DialogContent");
    const view = part.ownerDocument.defaultView;
    let scroller = dialog?.parentElement;
    while (scroller && view.getComputedStyle(scroller).overflowY !== "auto") scroller = scroller.parentElement;
    if (!scroller) return undefined;
    const saved = [scroller.style.paddingTop, scroller.style.paddingBottom];
    scroller.style.paddingTop = scroller.style.paddingBottom = `${PLAYER_GAP}px`;
    const fit = () => {
        // 1: the parts of a pixel these leave out, which would have the scroller scroll.
        const rest = dialog.offsetHeight - part.offsetHeight + 1;
        part.style.maxHeight = `${scroller.clientHeight - 2 * PLAYER_GAP - rest}px`;
    };
    fit();
    const observer = new view.ResizeObserver(fit);
    observer.observe(scroller);
    observer.observe(dialog);
    return () => {
        observer.disconnect();
        [scroller.style.paddingTop, scroller.style.paddingBottom] = saved;
    };
}

// Keeps Steam from answering its own two buttons, STEAM and Quick Access, while the
// recording shortcut is held: STEAM opens the menu as it is let go, unless the buttons
// pressed with it did something in Steam. That comes about when the backend tells of
// the letting go, so a moment longer. And never for long, should that not be told.
const SYSTEM_BUTTONS_ECHO_MS = 300;
const SYSTEM_BUTTONS_LIMIT_MS = 5000;
let systemButtonsHeld = false;
let systemButtonsTimer: any = null;
let systemButtonsSource: any = null;

export function freeSystemButtons() {
    clearTimeout(systemButtonsTimer);
    if (systemButtonsSource) delete systemButtonsSource.OnSystemButtonPress;
    systemButtonsSource = null;
    systemButtonsHeld = false;
}

export function holdSystemButtons(hold: boolean) {
    if (hold === systemButtonsHeld) return;
    systemButtonsHeld = hold;
    clearTimeout(systemButtonsTimer);
    systemButtonsTimer = setTimeout(freeSystemButtons, hold ? SYSTEM_BUTTONS_LIMIT_MS : SYSTEM_BUTTONS_ECHO_MS);
    if (!hold || systemButtonsSource) return;
    const source = window.FocusNavController?.m_rgGamepadInputSources
        ?.find?.((each: any) => typeof each?.OnSystemButtonPress === "function");
    if (!source) return;
    source.OnSystemButtonPress = () => {};
    systemButtonsSource = source;
}

// Keeps Steam's menu from blurring the game behind it, as Steam itself does on
// external displays: gamescope composites the screen for that blur, which puts the
// display's colors into a recording of its planes. What Steam asks for meanwhile,
// as when the display changes, is kept for when the hold ends.
let menuBlurHeld = false;
let releaseMenuBlur: (() => void) | null = null;

export function holdMenuBlur(hold: boolean) {
    if (hold === menuBlurHeld) return;
    menuBlurHeld = hold;
    try {
        if (!hold) {
            releaseMenuBlur?.();
            releaseMenuBlur = null;
            return;
        }
        const store = window.DFL?.findVar?.((value: any) => typeof value?.SetForceSuppressBlur === "function"
            && typeof value.m_bForceSuppressBlur === "boolean");
        if (!store) return;
        let wanted: boolean = store.m_bForceSuppressBlur;
        store.SetForceSuppressBlur(true);
        store.SetForceSuppressBlur = (suppress: boolean) => { wanted = suppress; };
        releaseMenuBlur = () => {
            delete store.SetForceSuppressBlur;
            store.SetForceSuppressBlur(wanted);
        };
    }
    catch {
        // Steam changed: its menu blurs the game as ever.
    }
}

// The element in what a component drew whose own component's source has text.
function drawnBy(node: any, text: string): any {
    if (Array.isArray(node)) {
        for (const child of node) {
            const found = drawnBy(child, text);
            if (found) return found;
        }
        return null;
    }
    if (!node?.props) return null;
    if (typeof node.type === "function" && String(node.type).includes(text)) return node;
    return drawnBy(node.props.children, text);
}

// node with the element found put in place of it, and what is around it made anew.
function replaced(node: any, found: any, by: any): any {
    if (node === found) return by;
    if (Array.isArray(node)) return node.map((child) => replaced(child, found, by));
    if (!node?.props?.children) return node;
    const children = replaced(node.props.children, found, by);
    return { ...node, props: { ...node.props, children } };
}

// Draws icon in Steam's header, left of the battery, where Steam's own recording icon
// is too: on its pages, and over a game with the Steam or the Quick Access menu open.
// Returns what takes it out again.
export function addHeaderIcon(icon: any): () => void {
    try {
        const header = window.DFL?.findVar?.((value: any) => !!value?.$$typeof && typeof value.type === "function"
            && String(value.type).includes("quickAccessHeader"));
        if (!header) return () => {};
        const original = header.type;
        const patched = (props: any) => {
            const drawn = original(props);
            try {
                const battery = drawnBy(drawn, "neverShowBatteryPercent");
                return battery ? replaced(drawn, battery, createElement(Fragment, { key: battery.key }, icon, battery)) : drawn;
            }
            catch {
                return drawn;
            }
        };
        patched.toString = () => String(original);  // still found by what it says
        // The headers already up keep the function they were first drawn with; they take
        // the other the next time they are drawn.
        const swap = (from: any, to: any) => {
            if (header.type !== from) return;  // another plugin's by now, which calls ours
            header.type = to;
            const left = [getReactRoot(document.getElementById("root") as HTMLElement)];
            while (left.length) {
                const fiber = left.pop();
                if (!fiber) continue;
                for (const side of [fiber, fiber.alternate]) {
                    if (side?.elementType === header && side.type === from) side.type = to;
                }
                left.push(fiber.sibling, fiber.child);
            }
        };
        const safely = (from: any, to: any) => {
            try {
                swap(from, to);
            }
            catch {
                // No fibers to read: only headers made from here on change.
            }
        };
        safely(original, patched);
        return () => safely(patched, original);
    }
    catch {
        // Steam changed: its header stays as it is.
        return () => {};
    }
}

// Steam's system settings arrive as a serialized CMsgSystemManagerSettings.
// Field 38 is display_colorgamut_labelset: which end of the color vibrancy
// slider is Native. The backend reads that from the display's EDID first and
// uses this only without one. Settings updates may carry only the changed fields.
const LABELSET_FIELD = 38;

let settingsRegistration: any = null;
let sentLabelset: number | null = null;

export function unwatchDisplaySettings() {
    settingsRegistration?.unregister?.();
    settingsRegistration = null;
}

export function watchDisplaySettings() {
    try {
        settingsRegistration = SteamClient.System.RegisterForSettingsChanges((data: any) => {
            try {
                const labelset = readVarintFields(data)[LABELSET_FIELD];
                if (labelset === undefined || labelset === sentLabelset) return;
                sentLabelset = labelset;
                setColorLabelset(labelset).catch(() => {});
            }
            catch {
                // An unreadable message leaves the Steam Deck model fallback in place.
            }
        });
    }
    catch {
        settingsRegistration = null;
    }
}
