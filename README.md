![Screen Recorder, a Decky Loader plugin: record the whole Game Mode screen, lighter than Steam's own recording. Low CPU use, minimal FPS drop, HDR games, instant replay, Steam UI and menus, overlays, MangoHud and cursor, one tap or a shortcut.](docs/banner.png)

# Screen Recorder

[English](#screen-recorder) · [한국어](#한국어)

A Decky Loader plugin that records the SteamOS Game Mode screen from the Quick Access menu (`…` button). Besides games, it can record the Steam UI, the Quick Access menu, MangoHud, and notifications. The panel follows your Steam language: Korean, or English for every other language.

## Features

- **Records the whole screen as it is**: UI, overlays and the cursor, everything on screen, on the device itself without a capture card.
- **Lighter than Steam's built-in recording**: With KMS, the default, recording takes about half the CPU and lowers a heavy game's frame rate less ([measurements](docs/performance.md)).
- **HDR games keep their look**: Recorded in HDR, or as SDR video with their highlights and colors preserved. [Screenshots](docs/guide.md#settings) of HDR games can also be saved in HDR as AVIF, or as PNG converted to SDR the same way.
- **From recording to playback inside Steam**: Record from the Quick Access menu, play recordings right away from the Recordings list with the controller, and [trim](docs/guide.md#settings) them to the part you want.
- **Save a moment after it happens**: Instant Replay holds up to the last 20 minutes of your game, ready to save. It can also save achievements by itself.
- **Start and stop without the menu**: A two-button shortcut, on the built-in controls or an external controller, and a recording icon in Steam's top bar.

## Requirements

- A SteamOS device in Game Mode (tested on Steam Deck)
- [Decky Loader](https://decky.xyz/)

## Install

1. Download `decky-screen-recorder-<version>.zip` from the [releases page](https://github.com/gomburger/decky-screen-recorder/releases/latest) to your Steam Deck.
2. Turn on Developer Mode in Decky's settings.
3. In Decky's **Developer** menu, choose **Install Plugin from ZIP File** and pick the downloaded file.

When a new version is out, a blue dot appears on the plugin's icon in Decky's list and on the panel's **Settings** tab. Press **Update** there to read the release notes and install it. You can also install updates the same way as above. Your settings are kept either way.

## Quick Start

1. Open **Decky → Screen Recorder** in the Quick Access menu.
2. Press the **Start Recording** card at the top. While recording, it shows the elapsed time.
3. Open the Quick Access menu again and press the card to stop and save. You can also select the recording icon in Steam's top bar, or use the [recording shortcut](docs/guide.md#settings).
4. Recordings are saved to `~/Videos/ScreenRecorder` (can be changed) as `Recording_<date-time>_<method>.mp4`. Replays have `_replay` at the end of the name.

## Capture Methods

Choose one from the **Capture Method** dropdown. The default is KMS.

| Method | What it records | Notes |
|---|---|---|
| **KMS** | Everything on screen, including the mouse cursor and overlays | Reads what the display shows directly. If it meets something it cannot read, such as some rare video formats, it turns on gamescope's forced composition from then until the recording ends, which costs more performance. If KMS cannot start, the plugin records with PipeWire. |
| **PipeWire** | Game, Steam UI, Quick Access menu, notifications, and the performance overlay (SteamOS 3.10 and later) | Records the copy of the screen that gamescope draws for recording. |

Connecting or disconnecting a monitor does not stop the recording. The video keeps the size of the screen it started on, with black bars if the new screen has another shape.

## Performance

Measured with 1.2.0 on a Steam Deck OLED with SteamOS 3.10 and the performance overlay on, recording at 60 FPS in H.264. In the tests repeated with 1.3.0, it cost the same.

- **Games that fill the GPU**: In Cyberpunk 2077 the frame rate dropped by 3–4% with both methods, against 7% with Steam's built-in recording. In a test load running at over 200 FPS it was 4% with KMS, 7% with PipeWire and 11% with Steam's. With the performance overlay off, PipeWire's drop there was about 5.5% (measured with 1.1.0).
- **Light games**: A 90 FPS game stayed at 90 FPS.
- **CPU used by recording**: With one core as 100%, both methods take 10–18%, and Steam's built-in recording 22–28%. Counting the extra work gamescope does for the recording as well, it is 11–19% against Steam's 31–36%.
- **HEVC, HDR and Instant Replay**: Recording in HEVC or HDR lowers the frame rate no more than H.264 does, nor does recording while Instant Replay is on. Using both at once takes 2–4% more CPU.
- **Replays of the game only**: With **Game Only** on, Instant Replay lowers the frame rate less: in the test load, 3.2% instead of 4.4% with KMS, and 5.6% instead of 7.2% with PipeWire (measured with 1.3.0).
- **Memory**: Recording uses about 50–70 MB more system memory with KMS and 75–95 MB with PipeWire. Steam's built-in recording uses 20–40 MB, as it runs inside Steam itself. Cyberpunk 2077 is left out here, because its own memory use varied more than this.

See the [performance report](docs/performance.md) for the full results, charts and how they were measured.

## User Guide

The [user guide](docs/guide.md) covers the rest:

- [Settings](docs/guide.md#settings): Every option in the five tabs, including screenshots, and the top bar icon
- [HDR](docs/guide.md#hdr): Recording HDR games in HDR or as SDR, and watching in HDR
- [Troubleshooting](docs/guide.md#troubleshooting): Messages and symptoms, and what to try
- [Known Limitations](docs/guide.md#known-limitations): What does not work, and where

## How It Works and Privacy

The plugin records with the FFmpeg and PipeWire included in SteamOS. Video and audio are recorded to separate files and then joined into one MP4. For KMS, root only hands the screen's images to a recorder running as the regular user; everything else runs as the regular user.

While a shortcut is on, the plugin reads the buttons of the built-in controls and of external controllers in Game Mode to notice it. Nothing it reads is stored or sent.

What Instant Replay holds stays in this device's memory or on its internal drive, and is deleted when you close the game.

**Watch in HDR** runs through a hidden non-Steam shortcut that the plugin adds to your library, and removes when you uninstall the plugin.

The plugin goes online only for its own updates: once a day to ask GitHub for the latest version (turn off **Automatic Update Check** to stop this), when you press **Check for Updates** or change **Include Pre-releases**, and when you open or install an update.

The plugin saves recordings and screenshots only on this device and never sends them anywhere. When you play one from the Recordings list, only that recording file is sent to the Steam UI, through an address reachable only from this device (127.0.0.1).

## License

MIT. See [LICENSE](LICENSE). `dist/index.js` bundles [@decky/api](https://github.com/SteamDeckHomebrew/loader-api) (LGPL-2.1); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

# 한국어

SteamOS 게임 모드 화면을 빠른 메뉴(Quick Access, `…` 버튼)에서 녹화하는 Decky Loader 플러그인입니다. 게임뿐 아니라 Steam UI와 빠른 메뉴, MangoHud와 알림까지 녹화할 수 있습니다. 화면 언어는 Steam 언어를 따릅니다(한국어, 그 외 언어는 영어).

## 특징과 장점

- **화면 전체를 그대로 녹화**: UI, 오버레이, 커서까지 화면에 보이는 모든 것을 캡처카드 없이 기기 하나로 녹화합니다.
- **Steam 내장 녹화보다 높은 성능**: 기본 방식인 KMS는 녹화에 쓰는 CPU가 절반 수준이고, GPU를 많이 쓰는 게임의 FPS도 덜 떨어집니다([측정 결과](docs/performance.ko.md)).
- **HDR 게임도 원래 느낌 그대로**: HDR로 녹화하거나, 밝은 부분과 색을 살려 SDR 영상으로 녹화합니다. HDR 게임의 [스크린샷](docs/guide.ko.md#설정)도 HDR 그대로 AVIF로 저장하거나, 같은 방식으로 SDR로 변환한 PNG로 저장할 수 있습니다.
- **Steam 안에서 녹화부터 재생까지**: 빠른 메뉴에서 녹화하고, 녹화 목록에서 게임패드로 바로 재생하며, 원하는 [구간만 잘라](docs/guide.ko.md#설정) 저장합니다.
- **지나간 장면도 저장**: 인스턴트 리플레이가 게임의 최근 장면을 최대 20분까지 남겨 두어, 원할 때 저장합니다. 도전 과제를 달성하면 자동으로 저장하게 할 수도 있습니다.
- **메뉴를 열지 않고 시작과 중지**: 내장·외부 컨트롤러의 버튼 두 개 단축키와 Steam 상단바의 녹화 아이콘으로 녹화를 다룹니다.

## 필요한 것

- 게임 모드로 실행 중인 SteamOS 기기 (Steam Deck에서 확인했습니다)
- [Decky Loader](https://decky.xyz/)

## 설치

1. [릴리스 페이지](https://github.com/gomburger/decky-screen-recorder/releases/latest)에서 `decky-screen-recorder-<version>.zip`을 Steam Deck에 내려받습니다.
2. Decky 설정에서 개발자 모드를 켭니다.
3. Decky 설정의 **개발자** 메뉴에서 **ZIP으로 플러그인 설치**를 선택하고 내려받은 파일을 고릅니다.

새 버전이 나오면 Decky 목록의 플러그인 아이콘과 패널의 **설정** 탭에 파란 점이 표시됩니다. 설정 탭에서 **업데이트**를 누르면 릴리스 노트를 보고 설치할 수 있습니다. 위와 같은 방법으로 설치해도 되며, 어느 쪽이든 설정은 유지됩니다.

## 빠른 시작

1. 빠른 메뉴에서 **Decky → Screen Recorder**를 엽니다.
2. 맨 위의 **녹화 시작** 카드를 누릅니다. 녹화하는 동안 카드에 경과 시간이 표시됩니다.
3. 다시 빠른 메뉴를 열고 카드를 누르면 중지하고 저장합니다. Steam 상단바의 녹화 아이콘이나 [녹화 단축키](docs/guide.ko.md#설정)로도 중지할 수 있습니다.
4. 녹화는 `~/Videos/ScreenRecorder`(변경 가능)에 `Recording_날짜시간_방식.mp4`로 저장됩니다. 리플레이는 이름 끝에 `_replay`가 붙습니다.

## 캡처 방식

**캡처 방식** 드롭다운에서 고릅니다. 기본은 KMS입니다.

| 방식 | 녹화 범위 | 참고 |
|---|---|---|
| **KMS** | 화면 전체 (마우스 커서, 오버레이 포함) | 디스플레이가 보여 주는 화면을 직접 읽습니다. 드문 영상 형식처럼 읽을 수 없는 화면을 만나면 그때부터 녹화가 끝날 때까지 gamescope 강제 합성을 켜며, 그동안 성능 비용이 늘어납니다. KMS로 시작하지 못하면 PipeWire로 녹화합니다. |
| **PipeWire** | 게임, Steam UI, 빠른 메뉴, 알림, 성능 오버레이(SteamOS 3.10부터) | gamescope가 녹화용으로 한 장 더 그리는 화면을 녹화합니다. |

녹화 중에 모니터를 연결하거나 분리해도 녹화가 이어집니다. 영상은 녹화를 시작한 화면의 크기를 유지하고, 새 화면의 비율이 다르면 검은 띠가 생깁니다.

## 성능

Steam Deck OLED(SteamOS 3.10)에서 성능 오버레이를 켜고, 1.2.0으로 60 FPS, H.264로 녹화하며 측정했습니다. 1.3.0에서 다시 잰 시험에서는 비용이 같았습니다.

- **GPU를 많이 쓰는 게임**: Cyberpunk 2077에서 FPS가 두 방식 모두 3\~4% 떨어졌고, Steam 내장 녹화는 7% 떨어졌습니다. 200 FPS가 넘는 시험 부하에서는 KMS 4%, PipeWire 7%, Steam 내장 녹화 11%였습니다. 성능 오버레이를 끄면 이 부하에서 PipeWire는 약 5.5%였습니다(1.1.0으로 측정).
- **가벼운 게임**: 90 FPS 게임은 90 FPS를 그대로 유지했습니다.
- **녹화에 쓰는 CPU**: 코어 하나를 100%로 볼 때 두 방식은 10\~18%, Steam 내장 녹화는 22\~28%입니다. gamescope가 녹화 때문에 더 쓰는 것까지 넣으면 11\~19% 대 31\~36%입니다.
- **HEVC, HDR, 인스턴트 리플레이**: HEVC나 HDR로 녹화하거나 리플레이를 켠 채 녹화해도 FPS가 H.264보다 더 떨어지지 않습니다. 녹화와 리플레이를 함께 쓰면 CPU를 2\~4% 더 씁니다.
- **게임 화면만 담는 리플레이**: **게임 화면만 녹화**를 켜면 인스턴트 리플레이의 FPS 손실이 줄어듭니다. 시험 부하에서 KMS는 4.4%에서 3.2%로, PipeWire는 7.2%에서 5.6%로 줄었습니다(1.3.0으로 측정).
- **메모리**: 녹화하는 동안 시스템 메모리를 KMS는 약 50\~70MB, PipeWire는 75\~95MB 더 씁니다. Steam 내장 녹화는 Steam 안에서 돌아 20\~40MB입니다. Cyberpunk 2077은 게임이 쓰는 메모리가 이보다 크게 변해서 뺐습니다.

자세한 결과와 그래프, 측정 방법은 [성능 보고서](docs/performance.ko.md)에 있습니다.

## 사용 설명서

나머지는 [사용 설명서](docs/guide.ko.md)에 있습니다.

- [설정](docs/guide.ko.md#설정): 스크린샷을 포함한 다섯 탭의 모든 옵션과 상단바 아이콘
- [HDR](docs/guide.ko.md#hdr): HDR 게임을 HDR이나 SDR로 녹화하기, HDR로 보기
- [문제 해결](docs/guide.ko.md#문제-해결): 안내 문구와 증상별로 해 볼 것
- [알려진 제한](docs/guide.ko.md#알려진-제한): 쓸 수 없는 기능과 조건

## 작동 방식과 개인정보

SteamOS에 포함된 FFmpeg와 PipeWire로 녹화합니다. 영상과 소리는 따로 저장한 뒤 하나의 MP4로 합칩니다. KMS에서는 root가 화면 이미지만 넘기고 녹화는 일반 사용자 권한으로 하며, 그 외는 모두 일반 사용자 권한으로 실행합니다.

단축키가 켜져 있으면 이를 알아채기 위해 게임 모드에서 내장·외부 컨트롤러의 버튼 입력을 읽습니다. 읽은 내용은 저장하거나 보내지 않습니다.

인스턴트 리플레이의 최근 장면은 이 기기의 메모리나 내장 저장소에만 두고, 게임을 종료하면 지웁니다.

**HDR로 보기**는 플러그인이 라이브러리에 추가하는 숨긴 비 Steam 바로가기로 실행됩니다. 플러그인을 제거하면 함께 지웁니다.

인터넷에는 플러그인을 업데이트할 때만 접속합니다. 하루 한 번 GitHub에 최신 버전을 물어보고(**업데이트 자동 확인**을 끄면 하지 않음), **업데이트 확인**을 누르거나 **사전 릴리스 포함**을 바꿀 때, 업데이트를 열고 설치할 때도 접속합니다.

플러그인은 녹화와 스크린샷을 이 기기에만 저장하고 외부로 보내지 않습니다. 녹화 목록에서 재생할 때는 이 기기 안에서만 접속되는 주소(127.0.0.1)로 녹화 파일만 Steam 화면에 보냅니다.

## 라이선스

MIT. [LICENSE](LICENSE)를 참고하세요. `dist/index.js`에 묶인 [@decky/api](https://github.com/SteamDeckHomebrew/loader-api)(LGPL-2.1)는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 있습니다.
