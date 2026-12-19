#!/usr/bin/env python3
"""Package the plugin for Decky's "Install Plugin from ZIP File".

Runs the tests, the frontend's too where Node is installed, checks that dist/ is what src/ builds to, where the build tools
are installed, and that it parses in Steam's own engine when Steam is reachable,
then writes decky-screen-recorder-<version>.zip, version from package.json, to the
folder above the project, and checks that every file in the zip matches its
source. `build.py DIR` writes to DIR instead.

The Python tests run in full (about 7 min). `--quick` runs only those well under a
second (SLOW_TESTS left out), unless what the slow ones test (FULL_TEST_INPUTS)
changed since the last full run passed: then in full anyway, unless `--force`
is given too, which runs the quick ones regardless (and records no full run). A
release build, to the folder above the project, always runs them in full.
"""

import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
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
    "plugin.json",
    "package.json",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "README.md",
    *DIST_FILES,
    "shaders/pq_to_sdr.glsl",
    "shaders/deck_hdr_to_sdr.glsl",
]
# A helper kept in the repository, not shipped: evaluates JavaScript in a Steam page.
CEF_EVAL = ROOT / "tools" / "cef_eval.py"
# The helper's VERSION this needs: 2 reads the expression from stdin. An older one
# would take "-" as the expression, and the check would pass as Steam not reached.
CEF_EVAL_VERSION = 2


# Tests that take more than about half a second (measured 2026-12-14: 98 of 208, 422
# of 429 s), mostly ones that record or draw. --quick leaves them out. A new slow test
# belongs here, or the quick run says it took too long.
SLOW_TESTS = {
    "test_shortcut_starts_and_stops_from_the_controllers_reports",
    "test_a_recording_is_in_the_log_view", "test_capture_on_a_drive_is_written_through", "test_capture_writes_nothing_as_root",
    "test_cached_hdr_start_does_not_stall", "test_comparison_records_pipewire_then_kms", "test_comparison_stops_early", "test_custom_save_folder",
    "test_deck_hdr_rolls_off_highlights", "test_deck_hdr_uses_brightness_settings",
    "test_drive_pulled_out_while_recording", "test_external_hdr_game_rolls_off_highlights",
    "test_external_hdr_game_uses_brightness_settings", "test_external_hdr_matches_gamescope",
    "test_failed_start_restores_composite", "test_hdr_falls_back_to_sdr", "test_hdr_tonemap_and_vulkan_encode",
    "test_header_only_kms_start_fails_fast", "test_internal_pq_panel_sdr_stays_sdr",
    "test_kms_retries_early_exit", "test_kms_start_drops_stalled_frames", "test_leftover_capture_is_recovered",
    "test_leftovers_found_in_default_folder_too", "test_lost_audio_is_reported", "test_microphone_mixed",
    "test_microphone_separate", "test_missing_microphone_is_reported", "test_monitor_saves_when_capture_dies",
    "test_mux_lines_up_start_times", "test_audio_codec_and_bitrate", "test_narrow_gamut_sdr_on_hdr_restores_colors", "test_sdr_lut_top_is_undone",
    "test_original_colors_are_restored", "test_pulled_drive_is_told_not_the_sound", "test_record_and_mux",
    "test_records_at_30_fps", "test_recovered_audio_drops_broken_packets",
    "test_restore_file_cleared_after_recording", "test_rgb10_falls_back_to_nv12", "test_rgb10_order",
    "test_sdr_on_external_hdr_uses_pq_path", "test_settings_files_never_follow_links",
    "test_stalled_kms_start_fails_fast", "test_state_events_follow_a_recording",
    "test_static_screen_passes_start_check", "test_timer_counts_from_video_start",
    "test_unretryable_error_fails_at_once",
    "test_hdr_colors_match_the_plugins_path", "test_no_framebuffer_ends_the_capture",
    "test_hdr_recording_without_copies", "test_hdr_recording_reads_the_planes",
    "test_hdr_planes_fall_back_to_the_composited_screen", "test_a_first_picture_of_another_kind_is_told_as_its_format",
    "test_a_first_picture_that_cannot_be_read_says_so", "test_failed_start_falls_back_to_ffmpeg", "test_off_file_records_through_ffmpeg",
    "test_pipewire_recording_without_copies", "test_pipewire_falls_back_to_gstreamer",
    "test_off_file_records_pipewire_through_gstreamer", "test_no_screenshot_waits_for_the_stream",
    "test_a_still_screen_starts_with_a_screenshot",
    "test_sdr_recording_reads_the_planes", "test_sdr_falls_back_to_a_composited_screen",
    "test_a_driver_that_cannot_give_the_planes_is_not_asked_again", "test_a_passing_failure_to_read_the_planes_is_tried_again",
    "test_sdr_with_the_off_file_is_composited", "test_colors_left_alone_when_off",
    "test_sdr_on_an_hdr_display_reads_the_planes", "test_a_cursor_moves_without_asking_the_plugin",
    "test_the_screen_gone_ends_the_capture", "test_an_unknown_buffer_has_gamescope_composite", "test_a_game_turning_hdr_is_read_on",
    "test_gamescope_compositing_by_itself_goes_on",
    "test_original_colors_only_while_composited", "test_composited_fallback_has_original_colors_throughout",
    "test_recording_goes_on_with_another_screen", "test_no_shaders_for_another_screen_keeps_the_old",
    "test_another_screen_with_colors_to_set", "test_another_screen_is_fitted_into_the_video",
    "test_back_to_the_first_screen", "test_each_picture_gets_the_shader_for_what_it_holds",
    "test_a_game_turning_to_scrgb_is_read_on", "test_begun_with_a_menu_over_the_game",
    "test_a_buffer_back_under_an_old_id_is_read_anew", "test_buffers_no_longer_shown_are_let_go",
    "test_the_end_is_told_once_nothing_is_captured",
    "test_recordings_no_taller_than_set", "test_a_smaller_video_of_the_whole_screen",
    "test_a_smaller_video_of_the_composited_screen", "test_shrinking_past_half_leaves_no_pixel_out",
    "test_thumbnails_and_delete", "test_mono_microphone_mixes_with_stereo_game",
    "test_another_screen_is_waited_for_until_it_is_lit",
    "test_hdr_turned_on_or_off_is_waited_for_until_gamescope_tells_it", "test_hdr_turned_on_and_off_in_the_same_mode",
    "test_a_screen_back_in_the_same_mode_is_found_again",
    "test_a_coming_sleep_saves_the_recording",
    "test_a_capture_ends_with_the_plugin",
    "test_a_recording_goes_on_without_hearing_of_sleep",
    "test_records_at_a_steady_rate_and_says_when", "test_stopped_before_any_picture",
    "test_colors_are_the_streams", "test_another_size_is_fitted", "test_frames_told_in_another_size_are_left_out",
    "test_an_hdr_games_picture_is_made_sdr_under_the_overlays", "test_an_scrgb_games_colors_are_hdr10s",
    "test_sleep_ends_the_recording", "test_sound_after_a_sleep_is_left_out",
    "test_planes_are_blended_as_the_display_does", "test_a_smaller_game_is_scaled_to_its_place",
}
QUICK_LIMIT_SEC = 10
# What the slow tests exercise: when any of it changed since the last full run
# passed (its hash in FULL_TEST_STAMP, outside the repository's files), --quick
# runs them all anyway.
FULL_TEST_INPUTS = ["main.py", "zerocopy.py", "shaders", "tests/test_recorder.py", "tests/test_zerocopy.py"]
TEST_MODULES = ["tests.test_recorder", "tests.test_zerocopy"]
FULL_TEST_STAMP = ROOT / ".git" / "screen-recorder-full-tests"
# Runs the tests whose names are not given, and names any given that no test has.
QUICK_RUNNER = """
import sys, unittest
modules, slow = sys.argv[1].split(","), set(sys.argv[2:])
def each(suite):
    for test in suite:
        yield from each(test) if isinstance(test, unittest.TestSuite) else [test]
tests = list(each(unittest.defaultTestLoader.loadTestsFromNames(modules)))
unknown = slow - {test.id().rsplit(".", 1)[-1] for test in tests}
if unknown:
    sys.exit("SLOW_TESTS names no test: " + ", ".join(sorted(unknown)))
result = unittest.TextTestRunner().run(unittest.TestSuite(t for t in tests if t.id().rsplit(".", 1)[-1] not in slow))
sys.exit(not result.wasSuccessful())
"""


def full_test_inputs_hash():
    digest = hashlib.sha256()
    for name in FULL_TEST_INPUTS:
        path = ROOT / name
        for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if file.is_file():
                digest.update(str(file.relative_to(ROOT)).encode() + b"\0" + file.read_bytes() + b"\0")
    return digest.hexdigest()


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
    command = ([sys.executable, "-B", "-c", QUICK_RUNNER, ",".join(TEST_MODULES), *sorted(SLOW_TESTS)] if quick
               else [sys.executable, "-B", "-m", "unittest", *TEST_MODULES])
    started = time.monotonic()
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    took = time.monotonic() - started
    if result.returncode:
        sys.exit(result.stderr)
    ran = [line for line in result.stderr.splitlines() if line.startswith("Ran ")]
    print(f"tests ({'quick' if quick else 'full'}: {why}): {ran[-1] if ran else 'no output'}, OK")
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
    result = subprocess.run(
        [node, "--test", "--test-reporter=tap", "tests/js/"], cwd=ROOT, capture_output=True, text=True, timeout=120,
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


def write_zip(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in FILES:
            archive.write(ROOT / file, f"{NAME}/{file}")


def check_zip(path, version):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if names != [f"{NAME}/{file}" for file in FILES]:
            sys.exit(f"unexpected files in {path}")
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
    print(f"{len(FILES)} files, version {version}")


if __name__ == "__main__":
    main()
