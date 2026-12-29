// What Steam puts in the page, not typed here. Decky's API, its UI library and
// React are imported instead.
declare const SteamClient: any;

interface Window {
    DeckyBackend?: any;
    DeckyPluginLoader?: any;
    DFL?: any;  // @decky/ui, for what its types here do not list yet
    FocusNavController?: any;
    LocalizationManager?: any;
    SteamUIStore?: any;
    appStore?: any;
    collectionStore?: any;
    settingsStore?: any;
}

// plugin.json, which the build puts in place of this import.
declare module "@decky/manifest" {
    const manifest: { name: string };
    export default manifest;
}
