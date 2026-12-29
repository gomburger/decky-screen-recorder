# Screen Recorder User Guide

[한국어](guide.ko.md)

Every setting, and what to do when something goes wrong. To install the plugin and make a first recording, see the [README](../README.md).

- [Settings](#settings)
- [HDR](#hdr)
- [Troubleshooting](#troubleshooting)
- [Known Limitations](#known-limitations)

## Settings

The panel has five tabs: **Display**, **Audio**, **Replay**, **Settings** and **Saved**. Move between them with L1/R1. The recording card at the top is the record button, and it stays there as you scroll. During a recording or a replay, the Display and Audio settings cannot be changed, except **Record Microphone**.

### <picture><source media="(prefers-color-scheme: dark)" srcset="icons/tab-display-dark.svg"><img src="icons/tab-display-light.svg" width="20" height="20" alt=""></picture> Display Tab

**Capture Method**: See [Capture Methods](../README.md#capture-methods).

**Keep Original Colors** (KMS, Auto by default): KMS records games in their original colors, without your display settings (mura correction, color vibrancy, color temperature, night mode). Only in a few cases does gamescope combine the screen itself with those settings, such as while a mouse cursor is visible (not one the game draws itself), with a 16:9 game in the **Fill** scaling mode, or with a game drawn at several times the screen's resolution; then the plugin sets your display settings back to neutral for the recording. While KMS records, the blur behind Steam's menu is turned off.

- **Auto**: Sets them to neutral only while gamescope combines the screen. As that starts, a few frames may record in your display's colors.
- **Always**: Sets them to neutral for the whole recording, so your screen shows it too until the recording ends: night mode and color temperature are off, and colors may look more vivid or paler depending on your color vibrancy. On Steam Deck OLED, panel unevenness (mura) may show. While only Instant Replay is recording, it works like **Auto**.
- **Off**: Never changes your screen. While gamescope combines the screen, your display settings show in the recording.

With **Auto**, your screen changes the same way only while gamescope combines the screen. Color vibrancy is matched to the color gamut of the connected display. If a display does not support it, the option is hidden.

**Video Codec** (H.264 by default, SteamOS 3.10 and later): H.264 opens everywhere. HEVC makes smaller files at the same quality, but older devices and some video editors may not open them.

**Quality** (High by default): Uses the same presets as Steam's game recording (Ultra, High, Medium, Low). With HEVC, every preset but Ultra uses about 20% less bitrate. Recording in HDR uses 25% more than the presets, following YouTube's recommended bitrates. With **Custom**, you pick a bitrate from 2–50 Mbps for every resolution.

**Max Height** (No Limit by default): Limits the recording to 1440, 1200, 1080, 800, 720 or 480 pixels high. The width keeps the screen's aspect ratio, and the video is never larger than the screen. The bitrate follows the recorded size.

**Frame Rate** (60 FPS by default): 30 FPS lowers the load while recording. The bitrate stays the same.

**HDR Games**, **HDR Peak Brightness** and **Keep HDR Highlights**: See [HDR](#hdr).

### <picture><source media="(prefers-color-scheme: dark)" srcset="icons/tab-audio-dark.svg"><img src="icons/tab-audio-light.svg" width="20" height="20" alt=""></picture> Audio Tab

**Audio Codec** (AAC by default): AAC opens in every player and video editor. Opus sounds better at the same bitrate, but some video editors cannot open it. If SteamOS's FFmpeg has no Opus encoder, the plugin records AAC.

**Bitrate** (160 kbps by default): 128 to 320 kbps, for the game audio and the microphone.

**Record Microphone** (off by default): Also records the default input device. You can also turn it on and off during a recording or a replay, except with the fallback methods (see [Known Limitations](#known-limitations)).

- **Record in Mono** (on by default): Combines the microphone channels into one, heard equally on both sides.
- **Save as Separate Track** (off by default): Saves the microphone as a second audio track instead of mixing it into the game audio.

### <picture><source media="(prefers-color-scheme: dark)" srcset="icons/tab-replay-dark.svg"><img src="icons/tab-replay-light.svg" width="20" height="20" alt=""></picture> Replay Tab

**Instant Replay** (off by default): Keeps recording while you play a game, holding only the latest moments, to save when you want. Save with the **Save** button next to the recording card, the [replay icon](#top-bar-icon) in Steam's top bar, or the shortcut. After each save the replay starts again from zero. It goes on during a normal recording, and you can save replays meanwhile. What you did not save is deleted when you close the game, when you connect or disconnect a monitor, or when the device goes to sleep. It costs as much performance as a normal recording. When both run, they share one capture.

**Replay Length** (30 seconds by default): 30 seconds to 20 minutes.

**Save Shortcut** (off by default, Steam Deck only): Saves a replay with two buttons, STEAM + R5 by default. Change them with the button below the toggle. Hold STEAM or Quick Access (⋯) first to keep the game from getting the presses. Otherwise the game gets them too, so pick buttons it does not use. The shortcut window tells you when a combination is also a Steam shortcut.

**Temporary Storage** (Auto by default): Where the latest moments are held until you save them. **Memory** writes nothing to the disk but holds only up to 512 MB, **SSD** keeps writing to the internal drive, and **Auto** picks the one that suits the size and the free memory.

### <picture><source media="(prefers-color-scheme: dark)" srcset="icons/tab-settings-dark.svg"><img src="icons/tab-settings-light.svg" width="20" height="20" alt=""></picture> Settings Tab

**Close Menu on Start** (off by default): Closes the Quick Access menu as soon as recording starts.

**Recording Sounds** (all on by default): Plays Steam's recording sounds when recording starts and stops, and when you save a replay. Each one can be turned off on its own. The start sound may be heard in the video.

**Saved Notification** (on by default): Shows a notification when a recording or replay is saved. Errors are always shown.

**Recording Shortcut** (off by default, Steam Deck only): Starts and stops recording with two buttons, STEAM + Menu (☰) by default. Change them with the button below the toggle. Hold STEAM or Quick Access (⋯) first to keep the game from getting the presses. Otherwise the game gets them too, so pick buttons it does not use. The shortcut window tells you when a combination is also a Steam shortcut.

**Tools**: Shows or hides the tools below.

**Check for Updates**: Looks for a new version now. If there is one, you can read its release notes and install it from the top of this tab. You cannot install it while recording.

**Automatic Update Check** (on by default): Looks for a new version once a day, even if you do not open the panel. It waits while you record, and during a game it looks only if you open the panel.

#### <picture><source media="(prefers-color-scheme: dark)" srcset="icons/tab-tools-dark.svg"><img src="icons/tab-tools-light.svg" width="20" height="20" alt=""></picture> Tools

**View Log**: Lists recent recordings and replays, how each was captured, and any problems in plain words, such as a fallback method and why it was used. When a recording uses a fallback method, the tools are shown by themselves, and a yellow dot marks the Settings tab and this button until you open it.

**Show Color Test Pattern**: Shows color bars full screen over the Steam UI, for checking a recording's colors. Tap the screen or wait 60 seconds to close it. It is hidden while a game runs.

### <picture><source media="(prefers-color-scheme: dark)" srcset="icons/tab-saved-dark.svg"><img src="icons/tab-saved-light.svg" width="20" height="20" alt=""></picture> Saved Tab

**Last Recording**: Press it to play the most recent recording right away.

**Recordings**: Shows the save folder's recordings, with how many there are and their total size. Choose one to play it. Copy, move or delete with the menu button (☰), or with the options button (three lines) in the player. A microphone saved as a separate track is not played.

**Save Folder**: Shows the free space and the folder. Press it to choose a drive (internal, microSD or USB), then a folder. Drives Game Mode does not mount, such as exFAT, are mounted for you. **Use Default Folder** goes back to `~/Videos/ScreenRecorder`.

**Safely Remove Drive**: Shown while a microSD card or USB drive is mounted. Choose the drive: the plugin finishes writing to it and unmounts it, and turns off a USB drive when nothing else shares its connection, so you can pull it out. If Steam games are on it, the plugin tells you first. It is unavailable while recording, saving, copying or moving.

### Top Bar Icon

While recording, a red recording icon appears in Steam's top bar, next to the battery. In a game the top bar shows while Steam's menu or the Quick Access menu is open. Select the icon and press A to stop and save.

While only Instant Replay is recording, a white replay icon appears instead. Press A on it to save a replay.

## HDR

KMS records HDR games in one of two ways, chosen in **HDR Games** (SteamOS 3.10 and later; before that, always converted). PipeWire records the screen as gamescope has already converted it to SDR.

- **Convert to SDR** (default): The plugin converts the game itself, easing off bright parts instead of clipping them so highlights keep their detail and color. The video looks right on any screen and in any app.
- **Record in HDR**: Saves the game's own HDR picture as HDR10 video in HEVC, as bright and vivid as the game on an HDR screen. Apps without HDR support may show it pale. Games without HDR still record as SDR.

KMS converts and encodes on the GPU (VAAPI) without copying frames through the CPU, so it takes far less CPU and less from the game's frame rate. If that cannot start, the plugin records the screen with gamescope's forced composition on, and failing that the older way, through ffmpeg. Neither of those can record in HDR.

- **HDR Peak Brightness**: Set it to the game's own HDR peak brightness. The default is the connected display's peak brightness. With **Record in HDR**, it is written in the file for TVs and players to adjust to.
- **Keep HDR Highlights** (**Convert to SDR** only): When on, everything records a little darker, but bright parts lose less detail.
- **HDR left on for an external monitor**: Non-HDR games and the Steam UI also record with normal brightness and color, as if HDR were off. While gamescope combines the screen, colors on some monitors may differ slightly from the original.
- **Built-in HDR screens on other devices**: The plugin reads the screen's HDR mode from gamescope's settings and converts to match. Not tested on devices other than Steam Deck OLED.

### Watch in HDR

Steam's own player can only show SDR, so HDR recordings look rougher there in bright parts. On an HDR screen with HDR on, press the **HDR** badge in the player, or **Watch in HDR** in its options, to watch the recording full screen in HDR. It goes on from where you were, and closing it brings you back to the Recordings list.

## Troubleshooting

| Symptom | What to try |
|---|---|
| "KMS capture got no picture from this display" | Switch **Capture Method** to **PipeWire**. |
| "Can't save to that folder", "The save folder's drive was not found", or recording does not start | Check that the microSD card or USB drive is connected, or press **Use Default Folder**. |
| "The save folder's drive was disconnected, so recording stopped" | Connect it again (press **Mount Again** if needed). The recording so far is saved as `Recording_<date-time>_recovered.mp4`. |
| MangoHud is missing from PipeWire recordings | Up to SteamOS 3.9, PipeWire does not record MangoHud (the performance overlay). Use **KMS**, or update to SteamOS 3.10 or later. |
| The mouse cursor is missing from PipeWire recordings | PipeWire only records a cursor the game draws itself. Use **KMS** to record the cursor. |
| KMS recording colors differ from what you saw on screen | KMS records the game's original colors without your display settings (color vibrancy, color temperature, night mode, and so on), so it may look different from your panel. See **Keep Original Colors**. |
| Games slow down more than usual, or recording takes more CPU | In the **Settings** tab, press **Tools** and open **View Log**. It shows whether the last recording used a fallback method, and why. |
| An HDR recording looks pale or washed out | The app or screen does not support HDR. Open it in a player that does, or use **Watch in HDR** on an HDR screen. To record for any screen, set **HDR Games** to **Convert to SDR**. |
| "Recording stopped unexpectedly" | Capture was cut off partway, for example because gamescope restarted. The part recorded so far was saved. |
| "Instant replay was turned off because of a problem" | Turn it on again. **View Log** shows why it stopped. |
| The plugin or Decky closed while recording | The next time the plugin starts, it restores your display settings and saves what was left of the recording as `Recording_<date-time>_recovered.mp4`. |

## Known Limitations

- KMS and PipeWire use SteamOS's FFmpeg libraries directly. When they are a version the plugin does not know, or the recording cannot start, the plugin falls back to the older methods. For HDR, the older method uses RADV's experimental Vulkan H.264 encoder. SteamOS updates may change how either behaves.
- With FFmpeg 9 (SteamOS 3.10), the older HDR method cannot start. If KMS cannot read the screen directly, HDR games are recorded without HDR conversion, so colors come out darker and paler.
- Tested on Steam Deck OLED (SteamOS 3.9 and 3.10) and a few external monitors. Other devices and displays may behave differently.
- Instant Replay, HEVC and **Record in HDR** do not work with the older methods.
- HEVC, **Record in HDR** and **Watch in HDR** are shown only where they work, which the plugin finds out from the device's video encoder and FFmpeg. On SteamOS, that is 3.10 and later.
- The shortcuts work only with Steam Deck's built-in controls, not with other controllers.
- FAT32 drives cannot hold recordings over 4 GB. A replay that large is saved to `~/Videos/ScreenRecorder` on the internal drive instead.
- Pulling out the save folder's drive while recording can lose or damage part of the recording. Use **Safely Remove Drive** before pulling out a microSD card or USB drive.
