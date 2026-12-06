// Layer 2: the calls main.py answers, through @decky/api.

import { addEventListener, callable, removeEventListener } from "@decky/api";

export const getState = callable<any[], any>("get_state");
export const clearError = callable<any[], any>("clear_error");
export const remountSaveFolder = callable<any[], any>("remount_save_folder");
export const retryRgb10 = callable<any[], any>("retry_rgb10");
export const setMethod = callable<any[], any>("set_method");
export const setQuality = callable<any[], any>("set_quality");
export const setCustomMbps = callable<any[], any>("set_custom_mbps");
export const setHdrPeak = callable<any[], any>("set_hdr_peak");
export const setHdrPaperWhite = callable<any[], any>("set_hdr_paper_white");
export const setFps = callable<any[], any>("set_fps");
export const setKmsOriginalColor = callable<any[], any>("set_kms_original_color");
export const setColorLabelset = callable<any[], any>("set_color_labelset");
export const setMic = callable<any[], any>("set_mic");
export const setMicMode = callable<any[], any>("set_mic_mode");
export const setMicMono = callable<any[], any>("set_mic_mono");
export const setCloseOnStart = callable<any[], any>("set_close_on_start");
export const startRecording = callable<any[], any>("start");
export const stopRecording = callable<any[], any>("stop");
export const startComparison = callable<any[], any>("compare");
export const setOutputDir = callable<any[], any>("set_output_dir");
export const listRecordings = callable<any[], any>("list_recordings");
export const deleteLeftover = callable<any[], any>("delete_leftover");
export const deleteRecording = callable<any[], any>("delete_recording");
export const transferRecordings = callable<any[], any>("transfer_recordings");
export const cancelTransfer = callable<any[], any>("cancel_transfer");
export const listDrives = callable<any[], any>("list_drives");
export const mountDrive = callable<any[], any>("mount_drive");

// The event main.py sends as the state changes (it has the same name).
const STATE_EVENT = "state_changed";

// Decky's API 1 has no events: there, everything is asked for on timers. Where it
// has them, the backend still may not send them (the state's "events"), and what
// is counted on is both (watch.ts).
export const eventsHeard = () => typeof addEventListener === "function";

// Listen to state changes, until the function it returns is called.
export function listenState(handle: (state: any) => void): () => void {
    if (!eventsHeard()) return () => {};
    const listener = addEventListener<[any]>(STATE_EVENT, handle);
    return () => removeEventListener(STATE_EVENT, listener);
}
