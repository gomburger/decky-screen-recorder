#!/usr/bin/env python3
"""Package the plugin for Decky's "Install Plugin from ZIP File".

Runs the tests, the frontend's too where Node is installed, checks that dist/ is what src/ builds to, where the build tools
are installed, and that it parses in Steam's own engine when Steam is reachable,
then writes decky-screen-recorder-<version>.zip, version from package.json, to the
folder above the project, and checks that every file in the zip matches its
source. `build.py DIR` writes to DIR instead.

The zip also holds the bytecode of the Python files (COMPILED), checked against
their hashes: Decky reads main.py's but writes none, and compiling main.py from source
leaves about 15 MiB in the plugin's process for as long as it runs. The system's
Python reads zerocopy.py's and sound.py's (main.ZEROCOPY_START), 5 MiB less while
recording. Python ignores bytecode of another version than its own (the file's name says which) or of
another source, and compiles as before.

The Python tests run in full (about 2 min, several at a time). `--quick` runs only those well under a
second (SLOW_TESTS left out), unless what the slow ones test (FULL_TEST_INPUTS)
changed since the last full run passed: then in full anyway, unless `--force`
is given too, which runs the quick ones regardless (and records no full run). A
release build, to the folder above the project, always runs them in full.
"""

import concurrent.futures
import hashlib
import importlib.util
import json
import pathlib
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent
NAME = "decky-screen-recorder"
OPTIONS = {"--quick", "--force"}
QUICK = "--quick" in sys.argv[1:]
FORCE = "--force" in sys.argv[1:]
FOLDERS = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
OUT = pathlib.Path(FOLDERS[0]) if FOLDERS else ROOT.parent
RELEASE = not FOLDERS
# The frontend as built, and its source map, for Steam's debugger.
DIST_FILES = ["dist/index.js", "dist/index.js.map"]
FILES = [
    "main.py",
    "zerocopy.py",
    "sound.py",
    "viewer.py",
    "plugin.json",
    "package.json",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "README.md",
    *DIST_FILES,
    "shaders/pq_to_sdr.glsl",
    "shaders/deck_hdr_to_sdr.glsl",
]
# Those of FILES whose bytecode is in the zip too, each right after its source.
COMPILED = ("main.py", "zerocopy.py", "sound.py")
# A pyc's flags for one checked against its source's hash (PEP 552).
PYC_CHECKED_HASH = 0b11
# A helper kept in the repository, not shipped: evaluates JavaScript in a Steam page.
CEF_EVAL = ROOT / "tools" / "cef_eval.py"
# The helper's VERSION this needs: 2 reads the expression from stdin. An older one
# would take "-" as the expression, and the check would pass as Steam not reached.
CEF_EVAL_VERSION = 2


# Tests that take more than about half a second (2026-12-24: 154 of 331), mostly ones
# that record or draw. --quick leaves them out. A new slow test belongs here, or the
# quick run says it took too long.
SLOW_TESTS = {
    "test_a_saved_capture_that_cannot_be_deleted_is_not_saved_again",
    "test_what_else_is_in_a_capture_folder_stays", "test_kms_in_place_of_pipewire_has_the_room_it_takes",
    "test_a_capture_that_records_no_more_is_saved_at_once", "test_a_recording_is_saved_as_it_ends_by_itself",
    "test_a_recordings_end_is_told_before_its_files_are_closed", "test_a_stream_that_is_taken_is_not_joined",
    "test_the_kernel_tells_of_gamescopes_threads", "test_each_failure_is_told_once", "test_without_steams_name_it_is_the_time",
    "test_one_that_is_not_steams_does_not_stand_in_for_steams", "test_a_conversion_ends_with_the_plugin",
    "test_another_app_in_front_makes_it_no_sooner_once_more", "test_turned_off_it_is_not_waited_for_to_be_tried_again",
    "test_one_gamescope_dropped_is_asked_for_after_the_others", "test_the_plugins_conversion",
    "test_a_screenshots_colors_are_the_recordings",
    "test_hevc_recordings", "test_hevc_replay_of_an_hdr_game", "test_hevc_saves_are_the_recordings_own_packets",
    "test_an_hevc_file_is_as_ffmpeg_wrote_it",
    "test_hdr10_keeps_an_hdr_games_picture", "test_hdr10_says_what_it_is", "test_hdr10_goes_on_whatever_is_on_the_screen",
    "test_an_hdr_displays_composited_picture_is_hdr10_already", "test_a_game_turning_hdr_on_is_told_once",
    "test_hdr_games_are_recorded_in_hdr", "test_replay_of_an_hdr_game_in_hdr", "test_replay_begun_under_the_viewer", "test_a_game_that_turns_hdr_on_begins_it_anew",
    "test_it_begins_where_the_player_was_and_b_closes_it", "test_left_and_right_seek_and_go_on_while_held",
    "test_l1_and_r1_step_and_the_last_shown_is_told", "test_one_that_cannot_be_shown_is_stepped_past_by_none",
    "test_steams_exit_game_ends_ffplay_too", "test_a_recording_stays_at_its_end",
    "test_a_touch_brings_the_bar_up_and_it_does_what_it_says", "test_a_finger_on_the_track_goes_there",
    "test_the_bar_is_there_for_a_moment_and_while_paused", "test_a_recording_stands_still_under_a_finger",
    "test_ffplay_told_the_wrong_way_round_is_told_again", "test_five_seconds_are_to_the_nearest_keyframe",
    "test_the_left_stick_is_as_left_and_right",
    "test_an_hdr_recording_in_the_list_and_the_player", "test_hevc_is_found_out_with_this_systems_encoder",
    "test_drawing_held_up_by_the_game_keeps_the_time", "test_saves_leave_no_more_memory_taken",
    "test_shortcut_starts_and_stops_from_the_controllers_reports",
    "test_the_shortcut_from_another_controller",
    "test_the_game_alone", "test_the_game_alone_begins_with_the_game", "test_the_game_alone_can_be_turned_on_and_off", "test_nothing_of_steams_stays_where_the_game_alone_is_wanted",
    "test_begun_without_the_game_in_front", "test_a_recording_of_it_has_all_of_the_screen",
    "test_a_recording_made_of_the_replay_of_the_game_alone", "test_a_recording_made_of_the_replay_of_the_game_alone_with_pipewire",
    "test_a_recording_of_the_game_alone_has_all_of_the_screen", "test_the_game_alone_with_pipewire", "test_the_game_alone_with_pipewire_in_place_of_kms",
    "test_a_part_is_as_it_was",
    "test_achievements_soon_after_another_are_one_clip", "test_achievements_that_keep_coming_wait_no_longer_than_the_first_is_kept",
    "test_an_achievement_is_in_the_clip_the_user_saves", "test_an_achievement_is_saved_before_the_replay_ends",
    "test_an_achievement_is_saved_before_another_games_scenes_are_alone", "test_what_a_sleep_or_the_captures_end_leaves_is_no_clip",
    "test_an_achievement_on_the_ssd_needs_room_for_two_more", "test_a_save_of_the_last_seconds_is_in_the_one_after_it",
    "test_replay_of_an_hdr_game", "test_little_memory_moves_it_to_the_ssd", "test_it_stands_back_for_a_recording",
    "test_a_change_of_the_settings_begins_it_anew", "test_another_screens_size_begins_it_anew", "test_it_is_tried_again_once",
    "test_a_sleep_begins_it_anew", "test_what_a_sleep_ends_is_no_failure", "test_a_dark_screen_is_waited_for", "test_only_a_dark_screen_is_waited_for", "test_a_sleep_without_a_game_excuses_nothing_later", "test_a_clip_that_cannot_be_saved",
    "test_a_clip_waits_for_the_save_folder", "test_clips_are_saved_while_it_goes_on", "test_the_shortcut_saves_it",
    "test_off_and_on_again_at_once", "test_the_microphone_is_turned_on_and_off_in_it",
    "test_the_microphone_is_turned_on_and_off_as_it_keeps",
    "test_mixed_sounds_that_start_later_are_not_early", "test_paused_its_device_is_closed_and_the_file_silent",
    "test_the_microphone_is_turned_on_and_off_as_it_records", "test_a_lost_microphone_is_no_longer_shown",
    "test_only_while_a_game_runs", "test_a_game_that_ends_while_recording", "test_it_waits_for_steam",
    "test_the_plugins_end_saves_what_was_asked_for", "test_the_list_of_apps_is_read_again",
    "test_one_that_cannot_start_is_turned_off", "test_a_save_waits_for_no_frame_that_does_not_come",
    "test_the_cards_clock_is_made_up_for_unheard", "test_a_hole_is_filled",
    "test_a_recording_is_in_the_log_view", "test_a_fallback_recording_is_noted_as_it_starts", "test_capture_on_a_drive_is_written_through", "test_capture_writes_nothing_as_root",
    "test_both_methods_record", "test_custom_save_folder",
    "test_deck_hdr_rolls_off_highlights",
    "test_drive_pulled_out_while_recording", "test_external_hdr_game_rolls_off_highlights",
    "test_external_hdr_matches_gamescope",
    "test_kms_retries_early_exit", "test_leftover_capture_is_recovered",
    "test_leftovers_found_in_default_folder_too", "test_lost_audio_is_reported", "test_microphone_mixed",
    "test_microphone_separate", "test_missing_microphone_is_reported", "test_monitor_saves_when_capture_dies",
    "test_mux_lines_up_start_times", "test_audio_codec_and_bitrate", "test_narrow_gamut_sdr_on_hdr_restores_colors", "test_sdr_lut_top_is_undone",
    "test_original_colors_are_restored", "test_pulled_drive_is_told_not_the_sound", "test_record_and_mux",
    "test_records_at_30_fps", "test_recovered_audio_drops_broken_packets",
    "test_restore_file_cleared_after_recording",
    "test_settings_files_never_follow_links",
    "test_state_events_follow_a_recording",
    "test_static_screen_passes_start_check", "test_timer_counts_from_video_start",
    "test_unretryable_error_fails_at_once",
    "test_hdr_recording_without_copies", "test_hdr_recording_reads_the_planes",
    "test_a_first_picture_of_another_kind_is_told_as_its_format",
    "test_a_first_picture_that_cannot_be_read_says_so",
    "test_pipewire_recording_without_copies", "test_pipewire_falls_back_to_gstreamer",
    "test_off_file_records_pipewire_through_gstreamer", "test_no_screenshot_waits_for_the_stream",
    "test_a_still_screen_starts_with_a_screenshot",
    "test_sdr_recording_reads_the_planes",
    "test_a_driver_that_cannot_give_the_planes_is_not_asked_again", "test_a_passing_failure_to_read_the_planes_is_tried_again",
    "test_colors_left_alone_when_off",
    "test_sdr_on_an_hdr_display_reads_the_planes", "test_a_cursor_moves_without_asking_the_plugin",
    "test_the_screen_gone_ends_the_capture", "test_an_unknown_buffer_has_gamescope_composite", "test_a_game_turning_hdr_is_read_on",
    "test_gamescope_compositing_by_itself_goes_on",
    "test_original_colors_only_while_composited",
    "test_recording_goes_on_with_another_screen", "test_no_shaders_for_another_screen_keeps_the_old",
    "test_another_screen_with_colors_to_set", "test_another_screen_is_fitted_into_the_video",
    "test_back_to_the_first_screen", "test_each_picture_gets_the_shader_for_what_it_holds",
    "test_a_game_turning_to_scrgb_is_read_on", "test_begun_with_a_menu_over_the_game",
    "test_a_buffer_back_under_an_old_id_is_read_anew", "test_new_buffers_under_ids_just_in_use_are_read",
    "test_buffers_no_longer_shown_are_let_go",
    "test_the_end_is_told_once_nothing_is_captured",
    "test_a_game_turned_hdr_reaches_the_plugin",
    "test_recordings_no_taller_than_set", "test_a_smaller_video_of_the_whole_screen",
    "test_shrinking_past_half_leaves_no_pixel_out",
    "test_thumbnails_and_delete", "test_mono_microphone_mixes_with_stereo_game",
    "test_another_screen_is_waited_for_until_it_is_lit",
    "test_hdr_turned_on_or_off_is_waited_for_until_gamescope_tells_it", "test_hdr_turned_on_and_off_in_the_same_mode",
    "test_a_screen_back_in_the_same_mode_is_found_again",
    "test_a_coming_sleep_saves_the_recording",
    "test_a_capture_ends_with_the_plugin",
    "test_a_save_ends_with_the_plugin", "test_a_recordings_start_is_no_failure_of_it",
    "test_a_recording_is_made_of_it", "test_a_setting_changed_beside_a_recording",
    "test_hdr_turned_on_beside_a_recording", "test_another_screen_beside_a_recording",
    "test_sound_that_stops_beside_a_recording", "test_another_game_beside_a_recording",
    "test_turned_off_and_on_beside_a_recording", "test_what_begins_anew_makes_no_recording",
    "test_a_game_that_ends_beside_its_recording", "test_a_recording_that_ends_by_itself_ends_alone",
    "test_a_recording_that_does_not_start_on_it", "test_a_recording_is_saved_as_the_capture_of_both_ends",
    "test_a_sleep_ends_a_recording_made_of_it", "test_a_recordings_files_that_do_not_end",
    "test_a_recording_being_saved_holds_up_no_replay", "test_a_drive_filling_up_is_left_to_the_recording",
    "test_none_is_left_though_told_again_and_again", "test_a_recording_of_it_has_what_was_plugged_in_since",
    "test_a_recordings_microphone_beside_the_replay", "test_a_recording_made_of_it_has_the_colors_set_throughout",
    "test_a_recording_made_of_the_replay", "test_a_microphone_turned_off_as_a_recording_looks_for_it_stays_off",
    "test_what_is_encoded_is_waited_for_on_a_drive_that_stands_still", "test_what_a_slow_drive_is_behind_with_is_waited_for",
    "test_two_saved_within_a_second_are_two",
    "test_a_recording_is_the_replays_own_packets", "test_an_opus_recording_is_the_replays_own_packets",
    "test_an_hevc_recording_is_the_replays_own_packets", "test_a_recording_is_from_when_it_was_asked_for_to_its_end",
    "test_a_recording_has_the_sound_that_came_before_its_picture",
    "test_a_recordings_microphone_begins_where_it_is_turned_on", "test_a_recording_that_cannot_be_written_ends_alone",
    "test_a_recording_goes_on_where_the_replays_drive_is_full", "test_a_slow_drive_of_a_recording_holds_up_no_replay",
    "test_recordings_leave_nothing_behind", "test_recordings_are_asked_for_on_stdin",
    "test_its_capture_is_of_no_recording", "test_a_full_drive_leaves_the_scene",
    "test_a_clip_being_copied_is_no_old_one", "test_what_starts_on_the_ssd_can_be_saved",
    "test_a_recording_goes_on_without_hearing_of_sleep",
    "test_records_at_a_steady_rate_and_says_when", "test_stopped_before_any_picture",
    "test_colors_are_the_streams", "test_another_size_is_fitted", "test_frames_told_in_another_size_are_left_out",
    "test_an_hdr_games_picture_is_made_sdr_under_the_overlays", "test_an_scrgb_games_colors_are_hdr10s",
    "test_sleep_ends_the_recording", "test_sound_after_a_sleep_is_left_out",
    "test_planes_are_blended_as_the_display_does", "test_a_smaller_game_is_scaled_to_its_place",
    "test_the_file_is_as_ffmpeg_wrote_it", "test_a_capture_killed_leaves_what_it_wrote",
    "test_a_drive_that_does_not_keep_up_ends_it", "test_it_starts_from_its_bytecode",
    "test_the_file_is_as_ffmpegs", "test_times_are_real", "test_killed_it_leaves_what_it_wrote",
    "test_a_server_gone_is_told_and_the_file_ended", "test_a_device_gone_does_not_end_it",
    "test_sound_that_ended_early_cuts_no_video", "test_video_length", "test_a_microphone_is_opened_after_the_sound",
    "test_sound_and_microphone_without_ffmpeg", "test_ffmpeg_records_the_sound_where_sound_py_cannot",
    "test_a_sound_that_ends_is_told_and_the_video_goes_on", "test_a_sound_that_does_not_end_holds_up_no_video",
    "test_saves_are_the_recordings_own_packets", "test_opus_saves_are_the_recordings_own_packets",
    "test_a_slow_save_holds_up_no_recording", "test_saves_are_asked_for_on_stdin",
    "test_a_killed_plugins_clips_are_written", "test_a_long_clip_is_waited_for_as_it_ends",
    "test_a_clip_still_being_written_is_not_taken", "test_a_clip_too_large_for_fat32",
    "test_another_game_goes_on_without_the_one_before", "test_another_game_after_one_in_hdr_begins_it_anew",
    "test_a_save_after_another_game_is_of_it_alone",
    "test_the_shaders_of_an_hdr_screen_without_copies", "test_shaders_without_copies_are_handed_over_in_memory",
    "test_what_kms_cannot_record_is_kept_with_pipewire", "test_a_kms_start_without_a_picture_goes_over_to_pipewire",
    "test_hdr_planes_fall_back_to_pipewire", "test_what_does_not_start_twice_goes_through_gstreamer",
    "test_the_colors_are_the_users_again_for_pipewire", "test_sdr_falls_back_to_pipewire",
    "test_off_file_records_kms_through_gstreamer_too", "test_a_recording_made_of_the_replay_in_place_of_kms",
    "test_a_pipewire_start_without_a_picture_is_no_recording", "test_an_achievement_outlives_a_save_there_is_no_room_for",
    "test_what_could_not_be_put_back_is_later", "test_each_goes_where_steam_said_it_does", "test_a_clip_takes_the_place_of_none",
    "test_only_the_plugins_own_folders_are_recovered", "test_what_cannot_be_told_of_is_not_taken_for_none",
    "test_a_capture_that_cannot_be_read_on_is_kept", "test_what_an_attempt_left_starts_no_other",
    "test_one_without_a_picture_is_not_waited_for_long", "test_a_conversion_ends_with_the_plugin_as_it_begins",
}
QUICK_LIMIT_SEC = 10
# What the slow tests exercise: when any of it changed since the last full run
# passed (its hash in FULL_TEST_STAMP, outside the repository's files), --quick
# runs them all anyway.
FULL_TEST_INPUTS = ["main.py", "zerocopy.py", "sound.py", "viewer.py", "shaders",
                    "tests/test_recorder.py", "tests/test_zerocopy.py", "tests/test_sound.py",
                    "tests/test_viewer.py"]
TEST_MODULES = ["tests.test_recorder", "tests.test_zerocopy", "tests.test_sound", "tests.test_viewer"]
FULL_TEST_STAMP = ROOT / ".git" / "screen-recorder-full-tests"
# A run is split into pieces of one class's tests, with at most SLOW_IN_A_PIECE slow
# ones, each piece in a process of its own and TEST_WORKERS at a time. They mostly
# wait for recordings in real time (2026-12-23, 8 threads: one at a time 561 s, 4 154 s,
# 5 125 s, 6 105 s); with 8, tests of when things happen failed.
TEST_WORKERS = 5
SLOW_IN_A_PIECE = 3
# Tests of when something happens, which others beside them delay: run after the rest, one at a time.
ALONE_TESTS = {"test_back_to_the_first_screen", "test_a_screen_back_in_the_same_mode_is_found_again"}
LIST_TESTS = """
import sys, unittest
def each(suite):
    for test in suite:
        yield from each(test) if isinstance(test, unittest.TestSuite) else [test.id()]
print("\\n".join(each(unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:]))))
"""


def full_test_inputs_hash():
    digest = hashlib.sha256()
    for name in FULL_TEST_INPUTS:
        path = ROOT / name
        for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if file.is_file():
                digest.update(str(file.relative_to(ROOT)).encode() + b"\0" + file.read_bytes() + b"\0")
    return digest.hexdigest()


def test_pieces(tests):
    """The tests, by their ids, in the pieces that are run together."""
    pieces, slow = [], 0
    for test in tests:
        owner, name = test.rsplit(".", 1)
        new = not pieces or pieces[-1][0].rsplit(".", 1)[0] != owner
        if new or (name in SLOW_TESTS and slow == SLOW_IN_A_PIECE):
            pieces.append([])
            slow = 0
        pieces[-1].append(test)
        slow += name in SLOW_TESTS
    return pieces


def run_piece(tests):
    """(how many ran, what was said of them if any failed)."""
    result = subprocess.run([sys.executable, "-B", "-m", "unittest", *tests], cwd=ROOT, capture_output=True, text=True)
    ran = re.search(r"^Ran (\d+) tests? in", result.stderr, re.MULTILINE)
    return int(ran[1]) if ran else 0, result.stderr if result.returncode else ""


def run_split(quick, workers=TEST_WORKERS):
    """Every test, or those not in SLOW_TESTS, several at a time: (how many ran, what was
    said of the failed ones)."""
    listed = subprocess.run([sys.executable, "-B", "-c", LIST_TESTS, *TEST_MODULES], cwd=ROOT, capture_output=True, text=True)
    tests = listed.stdout.split()
    if listed.returncode or not tests:
        return 0, listed.stderr or "no tests found"
    unknown = (SLOW_TESTS | ALONE_TESTS) - {test.rsplit(".", 1)[-1] for test in tests}
    if unknown:
        return 0, "SLOW_TESTS or ALONE_TESTS names no test: " + ", ".join(sorted(unknown))
    if quick:
        tests = [test for test in tests if test.rsplit(".", 1)[-1] not in SLOW_TESTS]
    alone = [test for test in tests if test.rsplit(".", 1)[-1] in ALONE_TESTS]
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(run_piece, test_pieces([test for test in tests if test not in alone])))
    results += [run_piece([test]) for test in alone]
    ran, failed = sum(count for count, _ in results), "\n".join(said for _, said in results if said)
    if ran != len(tests) and not failed:
        failed = f"{ran} of {len(tests)} tests ran"
    return ran, failed


def run_tests():
    current = full_test_inputs_hash()
    try:
        passed = FULL_TEST_STAMP.read_text(encoding="utf-8").strip()
    except OSError:
        passed = ""
    if RELEASE:
        quick, why = False, "release build"
    elif not QUICK:
        quick, why = False, "no --quick"
    elif passed != current and FORCE:
        quick, why = True, "--quick --force, though " + ", ".join(FULL_TEST_INPUTS) + " changed since the last full run"
    elif passed != current:
        quick, why = False, "--quick, but " + ", ".join(FULL_TEST_INPUTS) + " changed since the last full run"
    else:
        quick, why = True, "--quick, nothing the slow tests cover changed"
    started = time.monotonic()
    ran, failed = run_split(quick)
    took = time.monotonic() - started
    if failed:
        sys.exit(failed)
    print(f"tests ({'quick' if quick else 'full'}: {why}): {ran} ran in {took:.0f} s, OK")
    if quick and took > QUICK_LIMIT_SEC:
        print(f"tests: the quick run took {took:.0f} s; a slow test may be missing from SLOW_TESTS")
    if not quick and FULL_TEST_STAMP.parent.is_dir():
        FULL_TEST_STAMP.write_text(current + "\n", encoding="utf-8")


def check_frontend_build():
    """dist/ is committed, so that a release needs no Node: it has to be what src/
    builds to now. The build also type-checks src/ and stops on an error. Needs Node
    and the tools from package-lock.json (npm ci).

    Decky's rollup preset always builds into dist/, emptying it first, so the build
    runs there, and what was committed is put back if it fails or comes out different."""
    node = shutil.which("node")
    rollup = ROOT / "node_modules" / "rollup" / "dist" / "bin" / "rollup"
    if not node or not rollup.exists():
        print("frontend build check: skipped, " + ("no node" if not node else "no build tools (npm ci)"))
        return
    committed = {name: (ROOT / name).read_bytes() if (ROOT / name).exists() else None for name in DIST_FILES}
    try:
        result = subprocess.run(
            [node, str(rollup), "-c", "--silent"], cwd=ROOT, capture_output=True, text=True, timeout=300,
        )
    except subprocess.TimeoutExpired:
        result = None
    built = {name: (ROOT / name).read_bytes() if (ROOT / name).exists() else None for name in DIST_FILES}
    if result is None or result.returncode or built != committed:
        restore_dist(committed)
    if result is None:
        sys.exit("frontend build timed out")
    if result.returncode:
        sys.exit(f"frontend build failed:\n{result.stdout}{result.stderr}")
    if built != committed:
        sys.exit("dist/ is not what src/ builds to: run npm run build")
    print("frontend build check: dist/ is built from src/, OK")


def restore_dist(files):
    for name, data in files.items():
        path = ROOT / name
        if data is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)


def run_js_tests():
    """The frontend's tests under Node's own test runner: its pure functions from
    src/, and the built file loading with stand-ins for Decky and Steam."""
    node = shutil.which("node")
    if not node:
        print("js tests: skipped, no node")
        return
    # By name: Node 22 does not take their folder.
    files = sorted(str(path) for path in (ROOT / "tests" / "js").glob("*.test.mjs"))
    result = subprocess.run(
        [node, "--test", "--test-reporter=tap", *files], cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    if result.returncode:
        sys.exit(result.stdout + result.stderr)
    counts = dict(line[2:].split(" ", 1) for line in result.stdout.splitlines()
                  if line.startswith(("# tests ", "# pass ")))
    print(f"js tests: {counts.get('tests', '?')} run, {counts.get('pass', '?')} passed, OK")


def check_script():
    """Parse dist/index.js in Steam's engine, which is what runs it."""
    if not CEF_EVAL.exists():
        print("parse check: skipped, no CEF helper")
        return
    found = re.search(r"^VERSION = (\d+)$", CEF_EVAL.read_text(encoding="utf-8"), re.MULTILINE)
    if not found or int(found.group(1)) < CEF_EVAL_VERSION:
        sys.exit(f"parse check: {CEF_EVAL} is older than version {CEF_EVAL_VERSION} (reading stdin)")
    source = (ROOT / "dist/index.js").read_text(encoding="utf-8")
    source = "\n".join(line for line in source.split("\n") if not line.startswith("export "))
    expression = "(()=>{try{new Function(%s);return 'parse ok'}catch(e){return 'ERR '+e}})()" % json.dumps(source)
    # On stdin: the bundle is longer than one argument may be (128 KiB on Linux).
    result = subprocess.run(
        [sys.executable, str(CEF_EVAL), "SharedJSContext", "-"], input=expression, capture_output=True, text=True,
    )
    answer = result.stdout.strip()
    if "parse ok" in answer:
        print("parse check: ok")
    elif "ERR" in answer:
        sys.exit(f"parse check failed: {answer}")
    else:
        print("parse check: skipped, Steam not reachable")


def remove_caches():
    for cache in ROOT.rglob("__pycache__"):
        shutil.rmtree(cache)


def pyc(file):
    """Where a file's bytecode goes: __pycache__/main.cpython-314.pyc for main.py and Python 3.14."""
    return importlib.util.cache_from_source(file)


def bytecode(file):
    """A file compiled as Python would on reading it, to be read only while the file is the same."""
    with tempfile.TemporaryDirectory() as folder:
        out = pathlib.Path(folder) / "compiled.pyc"
        # dfile: the name in the code, the same wherever this builds (Python puts in the real one).
        py_compile.compile(str(ROOT / file), cfile=str(out), dfile=f"{NAME}/{file}", doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        return out.read_bytes()


def write_zip(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in FILES:
            archive.write(ROOT / file, f"{NAME}/{file}")
            if file in COMPILED:
                archive.writestr(f"{NAME}/{pyc(file)}", bytecode(file))


def check_pyc(file, data):
    """The file's bytecode is for this Python, checked against the file's hash, and that hash is the file's."""
    if data[:4] != importlib.util.MAGIC_NUMBER:
        sys.exit(f"{pyc(file)} is not for this Python")
    if int.from_bytes(data[4:8], "little") != PYC_CHECKED_HASH:
        sys.exit(f"{pyc(file)} is not checked against {file}")
    if data[8:16] != importlib.util.source_hash((ROOT / file).read_bytes()):
        sys.exit(f"{pyc(file)} is not {file}'s")


def check_zip(path, version):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        expected = [f"{NAME}/{name}" for file in FILES for name in ((file, pyc(file)) if file in COMPILED else (file,))]
        if names != expected:
            sys.exit(f"unexpected files in {path}")
        for file in COMPILED:
            check_pyc(file, archive.read(f"{NAME}/{pyc(file)}"))
        for file in FILES:
            if archive.read(f"{NAME}/{file}") != (ROOT / file).read_bytes():
                sys.exit(f"{file} in {path} differs from the source")
        shipped = json.loads(archive.read(f"{NAME}/package.json"))["version"]
    if shipped != version:
        sys.exit(f"version {shipped} in {path}, expected {version}")


def main():
    unknown = [arg for arg in sys.argv[1:] if arg.startswith("--") and arg not in OPTIONS]
    if unknown:
        sys.exit(f"unknown option {', '.join(unknown)}; options: {', '.join(sorted(OPTIONS))}")
    if FORCE and not QUICK:
        sys.exit("--force only goes with --quick")
    version = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
    run_tests()
    check_frontend_build()
    run_js_tests()
    check_script()
    remove_caches()
    OUT.mkdir(exist_ok=True)
    versioned = OUT / f"{NAME}-{version}.zip"
    write_zip(versioned)
    check_zip(versioned, version)
    print(f"{versioned}  {versioned.stat().st_size:,} bytes")
    print(f"{len(FILES)} files and the bytecode of {', '.join(COMPILED)}, version {version}")


if __name__ == "__main__":
    main()
