![Screen Recorder, a Decky Loader plugin: record the whole Game Mode screen, lighter than Steam's own recording. Low CPU use, minimal FPS drop, HDR games, instant replay, Steam UI and menus, overlays, MangoHud and cursor, one tap or a shortcut.](docs/banner.png)

# Screen Recorder

[English](#screen-recorder) · [한국어](#한국어)

A Decky Loader plugin that records the SteamOS Game Mode screen from the Quick Access menu (`…` button). Besides games, it can record the Steam UI, the Quick Access menu, MangoHud, and notifications. The panel follows your Steam language: Korean, or English for every other language.

## Features

- **Records the whole screen as it is**: UI, overlays and the cursor, everything on screen, on the device itself without a capture card.
- **Lighter than Steam's built-in recording**: With KMS, the default, recording takes less than half the CPU and lowers a heavy game's frame rate less ([measurements](docs/performance.md)).
- **HDR games keep their look**: Recorded as SDR video with their highlights and colors preserved.
- **From recording to playback inside Steam**: Record from the Quick Access menu, and play recordings right away from the Recordings list with the controller.
- **Save a moment after it happens**: Instant Replay holds the last 30 seconds to 5 minutes of your game, ready to save.
- **Start and stop without the menu**: A two-button shortcut on Steam Deck, and a recording icon in Steam's top bar.

## Requirements

- A SteamOS device in Game Mode (tested on Steam Deck)
- [Decky Loader](https://decky.xyz/)

## Install

1. Download `decky-screen-recorder-<version>.zip` from the [releases page](https://github.com/gomburger/decky-screen-recorder/releases/latest) to your Steam Deck.
2. Turn on Developer Mode in Decky's settings.
3. In Decky's **Developer** menu, choose **Install Plugin from ZIP File** and pick the downloaded file.

Install updates the same way. Your settings are kept.

## Quick Start

1. Open **Decky → Screen Recorder** in the Quick Access menu.
2. Press the **Start Recording** card at the top. While recording, it shows the elapsed time.
3. Open the Quick Access menu again and press the card to stop and save. You can also select the recording icon in Steam's top bar, or use the [recording shortcut](#settings).
4. Recordings are saved to `~/Videos/ScreenRecorder` (can be changed) as `Recording_<date-time>_<method>.mp4`. Replays have `_replay` at the end of the name.

## Capture Methods

Choose one from the **Capture Method** dropdown. The default is KMS.

| Method | What it records | Notes |
|---|---|---|
| **KMS** | Everything on screen, including the mouse cursor and overlays | Reads what the display shows directly. If it meets something it cannot read, such as some rare video formats, it turns on gamescope's forced composition from then until the recording ends, which costs more performance. |
| **PipeWire** | Game, Steam UI, Quick Access menu, notifications, and the performance overlay (SteamOS 3.10 and later) | Records the copy of the screen that gamescope draws for recording. |

Connecting or disconnecting a monitor does not stop the recording. The video keeps the size of the screen it started on, with black bars if the new screen has another shape. Only the fallback methods (see [Known Limitations](#known-limitations)) save and stop instead.

## Performance

Measured with 1.0.0-beta.1 while recording at 60 FPS on a Steam Deck OLED.

- **Games that fill the GPU**: The frame rate drops by about 3–6%. In Cyberpunk 2077 it was 3.4–4.5% with both methods. On SteamOS 3.10, PipeWire lowers it by about 7% while the performance overlay is on (measured with 1.1.0; about 5.5% with it off).
- **Light games**: A 90 FPS game stayed at 90 FPS.
- **CPU used by recording**: With one core as 100%, both methods take 11–15%, about half of Steam's built-in recording (24–31%). Counting the extra work gamescope does for the recording as well, it is 12–18% against Steam's 35–39%.
- **Compared with 0.13.0**: The frame rate drops less (Cyberpunk 2077: 6.3–7.0% before), and PipeWire uses about half the CPU it did.

See the [performance report](docs/performance.md) for the full results and charts.

## Settings

The panel has five tabs: **Display**, **Audio**, **Replay**, **Settings** and **Saved**. Move between them with L1/R1. The recording card at the top is the record button, and it stays there as you scroll. During a recording or a replay, the Display and Audio settings cannot be changed, except **Record Microphone**.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-display-dark.svg"><img src="docs/icons/tab-display-light.svg" width="20" height="20" alt=""></picture> Display Tab

**Capture Method**: See [Capture Methods](#capture-methods).

**Keep Original Colors** (KMS, Auto by default): KMS records games in their original colors, without your display settings (mura correction, color vibrancy, color temperature, night mode). Only in a few cases does gamescope combine the screen itself with those settings, such as while a mouse cursor is visible (not one the game draws itself), with a 16:9 game in the **Fill** scaling mode, or with a game drawn at several times the screen's resolution; then the plugin sets your display settings back to neutral for the recording. While KMS records, the blur behind Steam's menu is turned off.

- **Auto**: Sets them to neutral only while gamescope combines the screen. As that starts, a few frames may record in your display's colors.
- **Always**: Sets them to neutral for the whole recording, so your screen shows it too until the recording ends: night mode and color temperature are off, and colors may look more vivid or paler depending on your color vibrancy. On Steam Deck OLED, panel unevenness (mura) may show. During Instant Replay it works like **Auto**.
- **Off**: Never changes your screen. While gamescope combines the screen, your display settings show in the recording.

With **Auto**, your screen changes the same way only while gamescope combines the screen. Color vibrancy is matched to the color gamut of the connected display. If a display does not support it, the option is hidden.

**Quality** (High by default): Uses the same presets as Steam's game recording (Ultra, High, Medium, Low). With **Custom**, you pick a bitrate from 2–50 Mbps for every resolution.

**Max Height** (No Limit by default): Limits the recording to 1440, 1200, 1080, 800, 720 or 480 pixels high. The width keeps the screen's aspect ratio, and the video is never larger than the screen. The bitrate follows the recorded size.

**Frame Rate** (60 FPS by default): 30 FPS lowers the load while recording. The bitrate stays the same.

**HDR Peak Brightness** and **Keep HDR Highlights**: See [HDR](#hdr).

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-audio-dark.svg"><img src="docs/icons/tab-audio-light.svg" width="20" height="20" alt=""></picture> Audio Tab

**Audio Codec** (AAC by default): AAC opens in every player and video editor. Opus sounds better at the same bitrate, but some video editors cannot open it. If SteamOS's FFmpeg has no Opus encoder, the plugin records AAC.

**Bitrate** (160 kbps by default): 128 to 320 kbps, for the game audio and the microphone.

**Record Microphone** (off by default): Also records the default input device. You can also turn it on and off during a recording or a replay, except with the fallback methods (see [Known Limitations](#known-limitations)).

- **Record in Mono** (on by default): Combines the microphone channels into one, heard equally on both sides.
- **Save as Separate Track** (off by default): Saves the microphone as a second audio track instead of mixing it into the game audio.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-replay-dark.svg"><img src="docs/icons/tab-replay-light.svg" width="20" height="20" alt=""></picture> Replay Tab

**Instant Replay** (off by default): Keeps recording while you play a game, holding only the latest moments, to save when you want. Save with the **Save** button next to the recording card, the [replay icon](#top-bar-icon) in Steam's top bar, or the shortcut. After each save the replay starts again from zero. What you did not save is deleted when the game ends, when you start a normal recording, when you connect or disconnect a monitor, or when the device goes to sleep. It costs as much performance as a normal recording.

**Replay Length** (30 seconds by default): 30 seconds to 5 minutes.

**Save Shortcut** (off by default, Steam Deck only): Saves a replay with two buttons, STEAM + R5 by default. Change them with the button below the toggle. Hold STEAM or Quick Access (⋯) first to keep the game from getting the presses. Otherwise the game gets them too, so pick buttons it does not use. The shortcut window tells you when a combination is also a Steam shortcut.

**Temporary Storage** (Auto by default): Where the latest moments are held until you save them. **Memory** writes nothing to the disk but holds only up to 512 MB, **SSD** keeps writing to the internal drive, and **Auto** picks the one that suits the size and the free memory.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-settings-dark.svg"><img src="docs/icons/tab-settings-light.svg" width="20" height="20" alt=""></picture> Settings Tab

**Close Menu on Start** (off by default): Closes the Quick Access menu as soon as recording starts.

**Recording Sounds** (all on by default): Plays Steam's recording sounds when recording starts and stops, and when you save a replay. Each one can be turned off on its own. The start sound may be heard in the video.

**Saved Notification** (on by default): Shows a notification when a recording or replay is saved. Errors are always shown.

**Recording Shortcut** (off by default, Steam Deck only): Starts and stops recording with two buttons, STEAM + Menu (☰) by default. Change them with the button below the toggle. Hold STEAM or Quick Access (⋯) first to keep the game from getting the presses. Otherwise the game gets them too, so pick buttons it does not use. The shortcut window tells you when a combination is also a Steam shortcut.

**Tools**: Shows or hides the tools below.

#### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-tools-dark.svg"><img src="docs/icons/tab-tools-light.svg" width="20" height="20" alt=""></picture> Tools

**View Log**: Lists recent recordings and replays, how each was captured, and any problems in plain words, such as a fallback method and why it was used. When a recording uses a fallback method, the tools are shown by themselves, and a yellow dot marks the Settings tab and this button until you open it.

**Show Color Test Pattern**: Shows color bars full screen over the Steam UI, for checking a recording's colors. Tap the screen or wait 60 seconds to close it. It is hidden while a game runs.

**Compare PipeWire and KMS**: Records the same screen with PipeWire, then with KMS, 5 seconds each.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-saved-dark.svg"><img src="docs/icons/tab-saved-light.svg" width="20" height="20" alt=""></picture> Saved Tab

**Last Recording**: Press it to play the most recent recording right away.

**Recordings**: Shows the save folder's recordings, with how many there are and their total size. Choose one to play it. Copy, move or delete with the menu button (☰), or with the options button (three lines) in the player. A microphone saved as a separate track is not played.

**Save Folder**: Shows the free space and the folder. Press it to choose a drive (internal, microSD or USB), then a folder. Drives Game Mode does not mount, such as exFAT, are mounted for you. **Use Default Folder** goes back to `~/Videos/ScreenRecorder`.

**Safely Remove Drive**: Shown while a microSD card or USB drive is mounted. Choose the drive: the plugin finishes writing to it and unmounts it, and turns off a USB drive when nothing else shares its connection, so you can pull it out. If Steam games are on it, the plugin tells you first. It is unavailable while recording, saving, copying or moving.

### Top Bar Icon

While recording, a red recording icon appears in Steam's top bar, next to the battery. In a game the top bar shows while Steam's menu or the Quick Access menu is open. Select the icon and press A to stop and save.

While Instant Replay is recording, a white replay icon appears instead. Press A on it to save a replay.

## HDR

When you record an HDR game with KMS, the plugin converts it to SDR itself, easing off bright parts instead of clipping them so highlights keep their detail and color. PipeWire records the screen as gamescope has already converted it to SDR.

KMS converts and encodes HDR on the GPU (VAAPI H.264) without copying frames through the CPU, so it takes far less CPU and less from the game's frame rate. If that cannot start, the plugin records the screen with gamescope's forced composition on, and failing that the older way, through ffmpeg.

- **HDR Peak Brightness**: Set it to the game's own HDR peak brightness. The default is the connected display's peak brightness.
- **Keep HDR Highlights**: When on, everything records a little darker, but bright parts lose less detail.
- **HDR left on for an external monitor**: Non-HDR games and the Steam UI also record with normal brightness and color, as if HDR were off. While gamescope combines the screen, colors on some monitors may differ slightly from the original.
- **Built-in HDR screens on other devices**: The plugin reads the screen's HDR mode from gamescope's settings and converts to match. Not tested on devices other than Steam Deck OLED.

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
| "Recording stopped unexpectedly" | Capture was cut off partway, for example because gamescope restarted. The part recorded so far was saved. |
| "Instant replay was turned off because of a problem" | Turn it on again. **View Log** shows why it stopped. |
| The plugin or Decky closed while recording | The next time the plugin starts, it restores your display settings and saves what was left of the recording as `Recording_<date-time>_recovered.mp4`. |

## Known Limitations

- KMS and PipeWire use SteamOS's FFmpeg libraries directly. When they are a version the plugin does not know, or the recording cannot start, the plugin falls back to the older methods. For HDR, the older method uses RADV's experimental Vulkan H.264 encoder. SteamOS updates may change how either behaves.
- With FFmpeg 9 (SteamOS 3.10), the older HDR method cannot start. If KMS cannot read the screen directly, HDR games are recorded without HDR conversion, so colors come out darker and paler.
- Tested on Steam Deck OLED (SteamOS 3.9 and 3.10) and a few external monitors. Other devices and displays may behave differently.
- Instant Replay does not work with the older methods.
- The shortcuts work only with Steam Deck's built-in controls, not with other controllers.
- FAT32 drives cannot hold recordings over 4 GB.
- Pulling out the save folder's drive while recording can lose or damage part of the recording. Use **Safely Remove Drive** before pulling out a microSD card or USB drive.

## How It Works and Privacy

The plugin records with the FFmpeg and GStreamer included in SteamOS. Video and audio are recorded to separate files and then joined into one MP4. For KMS, root only hands the screen's images to a recorder running as the regular user; everything else runs as the regular user.

While a shortcut is on, the plugin reads the built-in controls' buttons in Game Mode to notice it. Nothing it reads is stored or sent.

What Instant Replay holds stays in this device's memory or on its internal drive, and is deleted when the game ends.

Recordings are saved only to the save folder on this device and are never sent anywhere. When you play one from the Recordings list, only that recording file is sent to the Steam UI, through an address reachable only from this device (127.0.0.1).

## License

MIT. See [LICENSE](LICENSE). `dist/index.js` bundles [@decky/api](https://github.com/SteamDeckHomebrew/loader-api) (LGPL-2.1); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

# 한국어

SteamOS 게임 모드 화면을 빠른 메뉴(Quick Access, `…` 버튼)에서 녹화하는 Decky Loader 플러그인입니다. 게임뿐 아니라 Steam UI와 빠른 메뉴, MangoHud와 알림까지 녹화할 수 있습니다. 화면 언어는 Steam 언어를 따릅니다(한국어, 그 외 언어는 영어).

## 특징과 장점

- **화면 전체를 그대로 녹화**: UI, 오버레이, 커서까지 화면에 보이는 모든 것을 캡처카드 없이 기기 하나로 녹화합니다.
- **Steam 내장 녹화보다 높은 성능**: 기본 방식인 KMS는 녹화에 쓰는 CPU가 절반 이하이고, GPU를 많이 쓰는 게임의 FPS도 덜 떨어집니다([측정 결과](docs/performance.ko.md)).
- **HDR 게임도 원래 느낌 그대로**: 밝은 부분과 색을 살려 SDR 영상으로 녹화합니다.
- **Steam 안에서 녹화부터 재생까지**: 빠른 메뉴에서 녹화하고, 녹화 목록에서 게임패드로 바로 재생합니다.
- **지나간 장면도 저장**: 인스턴트 리플레이가 게임의 최근 장면을 30초에서 5분까지 남겨 두어, 원할 때 저장합니다.
- **메뉴를 열지 않고 시작과 중지**: Steam Deck의 버튼 두 개 단축키와 Steam 상단바의 녹화 아이콘으로 녹화를 다룹니다.

## 필요한 것

- 게임 모드로 실행 중인 SteamOS 기기 (Steam Deck에서 확인했습니다)
- [Decky Loader](https://decky.xyz/)

## 설치

1. [릴리스 페이지](https://github.com/gomburger/decky-screen-recorder/releases/latest)에서 `decky-screen-recorder-<version>.zip`을 Steam Deck에 내려받습니다.
2. Decky 설정에서 개발자 모드를 켭니다.
3. Decky 설정의 **개발자** 메뉴에서 **ZIP으로 플러그인 설치**를 선택하고 내려받은 파일을 고릅니다.

업데이트도 같은 방법으로 설치하면 됩니다. 설정은 유지됩니다.

## 빠른 시작

1. 빠른 메뉴에서 **Decky → Screen Recorder**를 엽니다.
2. 맨 위의 **녹화 시작** 카드를 누릅니다. 녹화하는 동안 카드에 경과 시간이 표시됩니다.
3. 다시 빠른 메뉴를 열고 카드를 누르면 중지하고 저장합니다. Steam 상단바의 녹화 아이콘이나 [녹화 단축키](#설정)로도 중지할 수 있습니다.
4. 녹화는 `~/Videos/ScreenRecorder`(변경 가능)에 `Recording_날짜시간_방식.mp4`로 저장됩니다. 리플레이는 이름 끝에 `_replay`가 붙습니다.

## 캡처 방식

**캡처 방식** 드롭다운에서 고릅니다. 기본은 KMS입니다.

| 방식 | 녹화 범위 | 참고 |
|---|---|---|
| **KMS** | 화면 전체 (마우스 커서, 오버레이 포함) | 디스플레이가 보여 주는 화면을 직접 읽습니다. 드문 영상 형식처럼 읽을 수 없는 화면을 만나면 그때부터 녹화가 끝날 때까지 gamescope 강제 합성을 켜며, 그동안 성능 비용이 늘어납니다. |
| **PipeWire** | 게임, Steam UI, 빠른 메뉴, 알림, 성능 오버레이(SteamOS 3.10부터) | gamescope가 녹화용으로 한 장 더 그리는 화면을 녹화합니다. |

녹화 중에 모니터를 연결하거나 분리해도 녹화가 이어집니다. 영상은 녹화를 시작한 화면의 크기를 유지하고, 새 화면의 비율이 다르면 검은 띠가 생깁니다. 이전 방식으로 녹화할 때만([알려진 제한](#알려진-제한) 참고) 그때까지 저장하고 멈춥니다.

## 성능

Steam Deck OLED에서 1.0.0-beta.1로 60 FPS 녹화하며 측정했습니다.

- **GPU를 많이 쓰는 게임**: FPS가 약 3\~6% 떨어집니다. Cyberpunk 2077에서는 두 방식 모두 3.4\~4.5%였습니다. SteamOS 3.10에서 성능 오버레이를 켜고 PipeWire로 녹화하면 FPS가 약 7% 떨어집니다(1.1.0으로 측정, 끄면 약 5.5%).
- **가벼운 게임**: 90 FPS 게임은 90 FPS를 그대로 유지했습니다.
- **녹화에 쓰는 CPU**: 코어 하나를 100%로 볼 때 두 방식 모두 11\~15%로, Steam 내장 녹화(24\~31%)의 절반 정도입니다. gamescope가 녹화 때문에 더 쓰는 것까지 넣으면 12\~18% 대 35\~39%입니다.
- **0.13.0과 비교**: FPS가 덜 떨어지고(Cyberpunk 2077에서 전에는 6.3\~7.0%), PipeWire는 CPU를 전의 절반 정도만 씁니다.

자세한 결과와 그래프는 [성능 보고서](docs/performance.ko.md)에 있습니다.

## 설정

패널은 **화면**, **오디오**, **리플레이**, **설정**, **저장** 다섯 탭으로 나뉩니다. L1/R1로 탭을 옮깁니다. 맨 위의 녹화 카드가 녹화 버튼이며, 스크롤해도 위에 남습니다. 녹화나 리플레이 녹화 중에는 **마이크 녹음** 외의 화면·오디오 설정을 바꿀 수 없습니다.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-display-dark.svg"><img src="docs/icons/tab-display-light.svg" width="20" height="20" alt=""></picture> 화면 탭

**캡처 방식**: [캡처 방식](#캡처-방식)을 참고하세요.

**원본 색 유지** (KMS, 기본 자동): KMS는 화면 설정(무라 보정, 채도, 색온도, 야간 모드)을 뺀 게임의 원래 색으로 녹화합니다. 마우스 커서가 보이거나(게임이 직접 그리는 커서는 제외), 16:9 게임을 비율 모드 **채우기**로 실행하거나, 게임을 화면의 몇 배 해상도로 그리는 등 일부 경우에만 gamescope가 화면 설정을 넣어 화면을 합치며, 이때는 플러그인이 화면 설정을 원래대로 돌려 녹화합니다. KMS로 녹화하는 동안에는 Steam 메뉴 뒤의 흐림이 꺼집니다.

- **자동**: gamescope가 화면을 합치는 동안만 원래대로 돌립니다. 합치기 시작하는 순간 몇 프레임은 화면 설정의 색으로 담길 수 있습니다.
- **항상**: 녹화하는 내내 원래대로 돌리므로, 녹화가 끝날 때까지 화면에도 그대로 보입니다. 야간 모드와 색온도가 꺼지고, 채도 설정에 따라 화면 색이 진해지거나 흐려 보일 수 있습니다. Steam Deck OLED에서는 패널 얼룩(무라)이 보일 수 있습니다. 인스턴트 리플레이 중에는 **자동**과 같게 동작합니다.
- **끔**: 화면 설정을 바꾸지 않습니다. gamescope가 화면을 합치는 동안에는 화면 설정이 녹화에 담깁니다.

**자동**일 때는 gamescope가 화면을 합치는 동안만 화면이 이렇게 바뀝니다. 채도는 연결된 화면의 색역에 맞춰 바꿉니다. 화면에 따라 적용할 수 없으면 옵션이 보이지 않습니다.

**녹화 품질** (기본 높음): Steam 게임 녹화와 같은 프리셋(가장 높음, 높음, 중간, 낮음)을 씁니다. **직접 설정**을 고르면 해상도와 관계없이 2–50 Mbps 중에서 비트레이트를 정합니다.

**최대 세로 길이** (기본 제한 없음): 녹화의 세로 길이를 1440, 1200, 1080, 800, 720, 480픽셀로 제한합니다. 가로 길이는 화면 비율에 맞추고, 영상이 화면보다 커지지는 않습니다. 비트레이트는 녹화 크기를 따릅니다.

**프레임 레이트** (기본 60 FPS): 30 FPS로 낮추면 녹화 부담이 줄어듭니다. 비트레이트는 그대로입니다.

**HDR 최대 밝기**와 **HDR 하이라이트 보존**: [HDR](#hdr-1)을 참고하세요.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-audio-dark.svg"><img src="docs/icons/tab-audio-light.svg" width="20" height="20" alt=""></picture> 오디오 탭

**오디오 코덱** (기본 AAC): AAC는 모든 플레이어와 영상 편집 프로그램에서 열립니다. Opus는 같은 비트레이트에서 음질이 더 좋지만, 일부 영상 편집 프로그램에서 열리지 않을 수 있습니다. SteamOS의 FFmpeg에 Opus 인코더가 없으면 AAC로 녹화합니다.

**비트레이트** (기본 160 kbps): 128–320 kbps 중에서 고르며, 게임 소리와 마이크에 함께 적용됩니다.

**마이크 녹음** (기본 꺼짐): 기본 입력 장치를 함께 녹음합니다. 녹화나 리플레이 녹화 중에도 켜고 끌 수 있습니다. 이전 방식으로 녹화할 때만([알려진 제한](#알려진-제한) 참고) 바꿀 수 없습니다.

- **모노로 녹음** (기본 켜짐): 마이크 채널을 하나로 합쳐 양쪽에서 똑같이 들리게 합니다.
- **별도 트랙으로 저장** (기본 꺼짐): 게임 소리와 섞지 않고 두 번째 오디오 트랙으로 저장합니다.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-replay-dark.svg"><img src="docs/icons/tab-replay-light.svg" width="20" height="20" alt=""></picture> 리플레이 탭

**인스턴트 리플레이** (기본 꺼짐): 게임 중에 계속 녹화하면서 최근 장면만 남겨 두고, 원할 때 저장합니다. 녹화 카드 옆의 **저장** 버튼, Steam 상단바의 [리플레이 아이콘](#상단바-아이콘), 단축키로 저장합니다. 저장하면 0초부터 다시 녹화합니다. 저장하지 않은 장면은 게임이 끝나거나, 일반 녹화를 시작하거나, 모니터를 연결·분리하거나, 절전에 들어가면 지워집니다. 성능 비용은 일반 녹화와 같습니다.

**리플레이 길이** (기본 30초): 30초에서 5분까지 고릅니다.

**저장 단축키** (기본 꺼짐, Steam Deck만): 버튼 두 개로 리플레이를 저장합니다. 기본은 STEAM + R5이고, 토글 아래 버튼으로 바꿉니다. STEAM이나 빠른 메뉴(⋯) 버튼을 먼저 누르면 게임에 전달되지 않습니다. 그렇지 않은 조합은 게임에도 눌리니, 게임에서 쓰지 않는 버튼을 고르세요. Steam 단축키와 겹치는 조합이면 단축키 지정 창이 알려 줍니다.

**임시 저장 위치** (기본 자동): 저장하기 전까지 최근 장면을 둘 곳입니다. **메모리**는 디스크에 쓰지 않는 대신 512MB까지만 담고, **SSD**는 내장 저장소에 계속 씁니다. **자동**은 용량과 남은 메모리에 맞는 쪽을 고릅니다.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-settings-dark.svg"><img src="docs/icons/tab-settings-light.svg" width="20" height="20" alt=""></picture> 설정 탭

**녹화 시작 시 메뉴 닫기** (기본 꺼짐): 녹화를 시작할 때 빠른 메뉴를 바로 닫습니다.

**녹화 효과음** (기본 모두 켜짐): 녹화를 시작하고 끝낼 때와 리플레이를 저장할 때 Steam의 녹화 효과음을 냅니다. 하나씩 따로 끌 수 있습니다. 시작 소리는 영상에 담길 수 있습니다.

**저장 완료 알림** (기본 켜짐): 녹화나 리플레이가 저장되면 알림을 띄웁니다. 오류 알림은 항상 표시됩니다.

**녹화 단축키** (기본 꺼짐, Steam Deck만): 버튼 두 개로 녹화를 시작하고 중지합니다. 기본은 STEAM + 메뉴(☰)이고, 토글 아래 버튼으로 바꿉니다. STEAM이나 빠른 메뉴(⋯) 버튼을 먼저 누르면 게임에 전달되지 않습니다. 그렇지 않은 조합은 게임에도 눌리니, 게임에서 쓰지 않는 버튼을 고르세요. Steam 단축키와 겹치는 조합이면 단축키 지정 창이 알려 줍니다.

**도구**: 아래 도구를 펼치거나 접습니다.

#### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-tools-dark.svg"><img src="docs/icons/tab-tools-light.svg" width="20" height="20" alt=""></picture> 도구

**로그 보기**: 최근 녹화와 리플레이가 어떤 방식으로 녹화됐는지와 문제를 쉬운 말로 보여 줍니다. 이전 방식으로 녹화했다면 그 이유도 나옵니다. 이전 방식으로 녹화되면 도구가 저절로 펼쳐지고, 로그를 볼 때까지 설정 탭과 이 버튼에 노란 점이 표시됩니다.

**색상 테스트 패턴 표시**: 녹화 색을 확인할 수 있게 Steam UI 위에 색 막대를 전체 화면으로 띄웁니다. 화면을 누르거나 60초가 지나면 닫힙니다. 게임을 실행 중일 때는 보이지 않습니다.

**PipeWire·KMS 비교 녹화**: 같은 화면을 PipeWire와 KMS로 5초씩 차례로 녹화합니다.

### <picture><source media="(prefers-color-scheme: dark)" srcset="docs/icons/tab-saved-dark.svg"><img src="docs/icons/tab-saved-light.svg" width="20" height="20" alt=""></picture> 저장 탭

**최근 녹화**: 마지막 녹화를 누르면 바로 재생합니다.

**녹화 목록**: 저장 위치의 녹화를 개수, 전체 용량, 썸네일과 함께 보여 줍니다. 녹화를 고르면 재생합니다. 메뉴 버튼(☰)이나 재생 화면의 옵션 버튼(세 줄 아이콘)으로 복사, 이동, 삭제합니다. 별도 트랙으로 저장한 마이크 소리는 재생되지 않습니다.

**저장 위치**: 남은 공간과 폴더를 보여 줍니다. 누르면 드라이브(내장, microSD, USB)를 고른 뒤 폴더를 고릅니다. 게임 모드가 마운트하지 않는 exFAT 같은 드라이브도 알아서 마운트합니다. **기본 위치로 되돌리기**로 `~/Videos/ScreenRecorder`로 돌아갑니다.

**드라이브 안전하게 제거**: microSD 카드나 USB 드라이브가 마운트되어 있을 때 보입니다. 드라이브를 고르면 남은 내용을 다 쓰고 마운트를 해제하며, USB 드라이브는 연결을 함께 쓰는 다른 드라이브가 없으면 전원도 끕니다. 그 뒤 뽑으면 됩니다. Steam 게임이 들어 있으면 먼저 알려 줍니다. 녹화, 저장, 복사, 이동 중에는 쓸 수 없습니다.

### 상단바 아이콘

녹화하는 동안 Steam 상단바의 배터리 옆에 빨간 녹화 아이콘이 보입니다. 게임 중에는 Steam 메뉴나 빠른 메뉴를 열었을 때 상단바가 보입니다. 아이콘을 고르고 A를 누르면 중지하고 저장합니다.

인스턴트 리플레이가 녹화하는 동안에는 대신 흰색 리플레이 아이콘이 보이며, A를 누르면 리플레이를 저장합니다.

## HDR

KMS로 HDR 게임을 녹화하면 플러그인이 SDR로 변환하며, 밝은 부분을 잘라 내지 않고 부드럽게 줄여 하이라이트의 단계와 색을 살립니다. PipeWire는 gamescope가 SDR로 바꾼 화면을 그대로 녹화합니다.

KMS는 HDR 화면을 CPU로 복사하지 않고 GPU에서 바로 변환하고 인코딩(VAAPI H.264)하므로, CPU를 훨씬 적게 쓰고 게임 FPS도 덜 떨어뜨립니다. 이 방식으로 시작하지 못하면 gamescope 강제 합성을 켜고 녹화하고, 그것도 안 되면 이전 방식(ffmpeg)으로 녹화합니다.

- **HDR 최대 밝기**: 게임의 HDR 최대 밝기 설정과 같게 맞춥니다. 기본값은 연결된 화면의 최대 밝기입니다.
- **HDR 하이라이트 보존**: 켜면 전체가 조금 어두워지는 대신 밝은 부분이 덜 뭉개집니다.
- **외부 모니터에서 HDR을 켜 둔 경우**: HDR이 아닌 게임과 Steam 화면도 HDR을 끈 것처럼 정상적인 밝기와 색으로 녹화합니다. gamescope가 화면을 합치는 동안에는 모니터에 따라 색이 원본과 조금 다를 수 있습니다.
- **다른 기기의 내부 HDR 화면**: gamescope 설정에서 화면의 HDR 방식을 읽어 맞게 변환합니다. Steam Deck OLED 외의 기기에서는 확인하지 못했습니다.

## 문제 해결

| 증상 | 해 볼 것 |
|---|---|
| "KMS 캡처가 이 화면의 영상을 받지 못했습니다" | 캡처 방식을 **PipeWire**로 바꿔 녹화합니다. |
| "그 폴더에는 저장할 수 없습니다", "저장 위치 드라이브를 찾을 수 없습니다" 또는 녹화가 시작되지 않음 | microSD 카드나 USB 드라이브가 연결되어 있는지 확인하거나 **기본 위치로 되돌리기**를 누릅니다. |
| "저장 위치 드라이브 연결이 끊겨 녹화가 중단되었습니다" | 다시 연결합니다(필요하면 **다시 마운트**). 그때까지의 녹화는 `Recording_날짜시간_recovered.mp4`로 저장됩니다. |
| PipeWire 녹화에 MangoHud가 안 나옴 | SteamOS 3.9까지는 PipeWire에 MangoHud(성능 오버레이)가 녹화되지 않습니다. **KMS**를 쓰거나 SteamOS 3.10 이상으로 업데이트합니다. |
| PipeWire 녹화에 마우스 커서가 안 나옴 | 게임 화면에 직접 그리는 커서가 아니면 PipeWire에는 녹화되지 않습니다. 커서까지 녹화하려면 **KMS**를 씁니다. |
| KMS 녹화 색이 화면에서 본 것과 다름 | KMS는 화면 설정(채도, 색온도, 야간 모드 등)을 뺀 게임의 원래 색으로 녹화하므로, 패널 특성에 따라 화면과 다르게 보일 수 있습니다. **원본 색 유지**를 참고하세요. |
| 게임이 평소보다 느려지거나 녹화가 CPU를 더 씀 | **설정** 탭에서 **도구**를 펼치고 **로그 보기**를 엽니다. 마지막 녹화가 이전 방식으로 녹화됐는지와 그 이유가 나옵니다. |
| "녹화가 예기치 않게 중단되었습니다" | gamescope가 다시 시작되는 등 캡처가 도중에 끊긴 경우입니다. 그때까지 녹화된 부분은 저장되어 있습니다. |
| "문제가 생겨 인스턴트 리플레이가 꺼졌습니다" | 다시 켭니다. 꺼진 이유는 **로그 보기**에 나옵니다. |
| 녹화 중 플러그인이나 Decky가 꺼짐 | 다음에 플러그인이 시작될 때 화면 설정을 되돌리고, 남은 녹화를 `Recording_날짜시간_recovered.mp4`로 저장합니다. |

## 알려진 제한

- KMS와 PipeWire는 SteamOS의 FFmpeg 라이브러리를 직접 사용합니다. 플러그인이 모르는 버전이거나 녹화를 시작하지 못하면 이전 방식으로 녹화합니다. HDR의 이전 방식은 RADV의 실험 기능인 Vulkan H.264 인코더를 사용합니다. SteamOS 업데이트로 동작이 달라질 수 있습니다.
- FFmpeg 9(SteamOS 3.10)에서는 HDR의 이전 방식을 시작할 수 없습니다. KMS가 화면을 직접 읽지 못하면 HDR 게임을 HDR 변환 없이 녹화하므로 색이 어둡고 옅게 담깁니다.
- Steam Deck OLED(SteamOS 3.9와 3.10)와 외부 모니터 몇 대에서 확인했습니다. 다른 기기와 화면에서는 동작이 다를 수 있습니다.
- 인스턴트 리플레이는 이전 방식에서 동작하지 않습니다.
- 단축키는 Steam Deck의 내장 컨트롤러에서만 동작하고, 다른 컨트롤러에서는 동작하지 않습니다.
- FAT32 드라이브에는 4GB가 넘는 녹화를 담을 수 없습니다.
- 녹화 중 저장 위치 드라이브를 뽑으면 녹화 일부가 사라지거나 손상될 수 있습니다. microSD 카드나 USB 드라이브를 뽑기 전에는 **드라이브 안전하게 제거**를 누르세요.

## 작동 방식과 개인정보

SteamOS에 포함된 FFmpeg와 GStreamer로 녹화합니다. 영상과 소리는 따로 저장한 뒤 하나의 MP4로 합칩니다. KMS에서는 root가 화면 이미지만 넘기고 녹화는 일반 사용자 권한으로 하며, 그 외는 모두 일반 사용자 권한으로 실행합니다.

단축키가 켜져 있으면 이를 알아채기 위해 게임 모드에서 내장 컨트롤러의 버튼 입력을 읽습니다. 읽은 내용은 저장하거나 보내지 않습니다.

인스턴트 리플레이의 최근 장면은 이 기기의 메모리나 내장 저장소에만 두고, 게임이 끝나면 지웁니다.

녹화 파일은 이 기기의 저장 위치에만 저장하고 외부로 보내지 않습니다. 녹화 목록에서 재생할 때는 이 기기 안에서만 접속되는 주소(127.0.0.1)로 녹화 파일만 Steam 화면에 보냅니다.

## 라이선스

MIT. [LICENSE](LICENSE)를 참고하세요. `dist/index.js`에 묶인 [@decky/api](https://github.com/SteamDeckHomebrew/loader-api)(LGPL-2.1)는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 있습니다.
