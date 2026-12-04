// What Steam puts in the page, not typed here. Decky's API, its UI library and
// React are imported instead.
declare const SteamClient: any;

interface Window {
    FocusNavController?: any;
    LocalizationManager?: any;
    settingsStore?: any;
}

// plugin.json, which the build puts in place of this import.
declare module "@decky/manifest" {
    const manifest: { name: string };
    export default manifest;
}
