// Layer 2: the calls main.py answers, through @decky/api.

import { addEventListener, callable, removeEventListener } from "@decky/api";

export const getState = callable<any[], any>("get_state");
export const clearError = callable<any[], any>("clear_error");
export const remountSaveFolder = callable<any[], any>("remount_save_folder");
export const setMethod = callable<any[], any>("set_method");
export const setVideoCodec = callable<any[], any>("set_video_codec");
export const setHdrGames = callable<any[], any>("set_hdr_games");
export const setQuality = callable<any[], any>("set_quality");
export const setCustomMbps = callable<any[], any>("set_custom_mbps");
export const setHdrPeak = callable<any[], any>("set_hdr_peak");
export const setHdrPaperWhite = callable<any[], any>("set_hdr_paper_white");
export const setFps = callable<any[], any>("set_fps");
export const setMaxHeight = callable<any[], any>("set_max_height");
export const setOriginalColors = callable<any[], any>("set_original_colors");
export const setColorLabelset = callable<any[], any>("set_color_labelset");
export const setAudioCodec = callable<any[], any>("set_audio_codec");
export const setAudioKbps = callable<any[], any>("set_audio_kbps");
export const setMic = callable<any[], any>("set_mic");
export const setMicMode = callable<any[], any>("set_mic_mode");
export const setMicMono = callable<any[], any>("set_mic_mono");
export const setCloseOnStart = callable<any[], any>("set_close_on_start");
export const setSound = callable<any[], any>("set_sound");
export const setSavedToast = callable<any[], any>("set_saved_toast");
export const setShortcut = callable<any[], any>("set_shortcut");
export const setShortcutButtons = callable<any[], any>("set_shortcut_buttons");
export const captureShortcut = callable<any[], any>("capture_shortcut");
export const cancelShortcutCapture = callable<any[], any>("cancel_shortcut_capture");
export const setReplay = callable<any[], any>("set_replay");
export const saveReplay = callable<any[], any>("save_replay");
export const setReplayGameOnly = callable<any[], any>("set_replay_game_only");
export const setReplayAchievements = callable<any[], any>("set_replay_achievements");
export const achievementReached = callable<any[], any>("achievement_reached");
export const setReplaySeconds = callable<any[], any>("set_replay_seconds");
export const setReplayStore = callable<any[], any>("set_replay_store");
export const setReplayShortcut = callable<any[], any>("set_replay_shortcut");
export const setReplayShortcutButtons = callable<any[], any>("set_replay_shortcut_buttons");
export const setHdrScreenshots = callable<any[], any>("set_hdr_screenshots");
export const setHdrScreenshotsKeep = callable<any[], any>("set_hdr_screenshots_keep");
export const screenshotStarted = callable<any[], any>("screenshot_started");
export const screenshotWritten = callable<any[], any>("screenshot_written");
export const screenshotFolderProblem = callable<any[], any>("screenshot_folder_problem");
export const setTools = callable<any[], any>("set_tools");
export const checkUpdate = callable<any[], any>("check_update");
export const setUpdateCheck = callable<any[], any>("set_update_check");
export const setUpdatePrereleases = callable<any[], any>("set_update_prereleases");
export const getUpdateNotes = callable<any[], any>("get_update_notes");
export const prepareUpdate = callable<any[], any>("prepare_update");
export const handOverUpdate = callable<any[], any>("hand_over_update");
export const getLog = callable<any[], any>("get_log");
export const startRecording = callable<any[], any>("start");
export const stopRecording = callable<any[], any>("stop");
export const setOutputDir = callable<any[], any>("set_output_dir");
export const listRecordings = callable<any[], any>("list_recordings");
export const viewerUsable = callable<any[], any>("viewer_usable");
export const startViewer = callable<any[], any>("start_viewer");
export const viewerEnded = callable<any[], any>("viewer_ended");
export const deleteLeftover = callable<any[], any>("delete_leftover");
export const deleteRecording = callable<any[], any>("delete_recording");
export const transferRecordings = callable<any[], any>("transfer_recordings");
export const trimPoints = callable<any[], any>("trim_points");
export const trimRecording = callable<any[], any>("trim_recording");
export const cancelTransfer = callable<any[], any>("cancel_transfer");
export const listDrives = callable<any[], any>("list_drives");
export const mountDrive = callable<any[], any>("mount_drive");
export const removableDrives = callable<any[], any>("removable_drives");
export const removeDrive = callable<any[], any>("remove_drive");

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
