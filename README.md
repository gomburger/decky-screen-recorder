![Screen Recorder recording from the Steam Deck Quick Access menu](docs/screenshot.png)

# Screen Recorder

[English](#screen-recorder) · [한국어](#한국어)

A Decky Loader plugin that records the SteamOS Game Mode screen from the Quick Access menu (`…` button). Besides games, it can record the Steam UI, the Quick Access menu, MangoHud, and notifications. The panel follows your Steam language: Korean, or English for every other language.

## Features

- **Records the whole screen as it is**: UI, overlays and the cursor, everything on screen, on the device itself without a capture card.
- **HDR games keep their look**: Recorded as SDR video with their highlights and colors preserved.
- **From recording to playback inside Steam**: Record from the Quick Access menu, and play recordings right away from the Recordings list with the controller.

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
2. Press **Start Recording**. The recording card shows the elapsed time.
3. Open the Quick Access menu again and press **Stop and Save**.
4. Recordings are saved to `~/Videos/ScreenRecorder` (can be changed) as `Recording_<date-time>_<method>.mp4`.

## Capture Methods

Choose one from the **Capture Method** dropdown. The default is KMS.

| Method | What it records | Notes |
|---|---|---|
| **KMS** | Everything on screen, including the mouse cursor and overlays | Turns on gamescope's forced composition while recording. |
| **PipeWire** | Game, Steam UI, Quick Access menu, and notifications | In rare cases gamescope may crash when a recording ends. This has not happened in real-world testing. |

## Settings

**Close Menu on Start** (off by default): Closes the Quick Access menu as soon as recording starts.

**Record Original Colors** (KMS, on by default): Only while recording, sets mura correction, color vibrancy, color temperature, and night mode back to neutral so the game records in its original colors, then restores them. Color vibrancy is matched to the color gamut of the connected display. The screen may look different while recording. If a display does not support it, the option is hidden.

**Quality** (High by default): Uses the same presets as Steam's game recording (Ultra, High, Medium, Low). With **Custom**, you pick a bit rate from 2–50 Mbps for every resolution.

**Frame Rate** (60 FPS by default): 30 FPS lowers the load while recording. The resolution follows the screen.

**Record Microphone** (off by default): Also records the default input device.

- **Record in Mono** (on by default): Combines the microphone channels into one, heard equally on both sides.
- **Save as Separate Track** (off by default): Saves the microphone as a second audio track instead of mixing it into the game audio.

**Change Save Folder**: Choose a drive (internal, microSD or USB), then a folder. Drives Game Mode does not mount, such as exFAT, are mounted for you. **Use Default Folder** goes back to `~/Videos/ScreenRecorder`.

**Last recording**: Press it to play the most recent recording right away.

**Recordings**: Shows the save folder's recordings with thumbnails. Choose one to play it. Copy, move or delete with the menu button (☰), or with **Options** in the player. A microphone saved as a separate track is not played.

## HDR

When you record an HDR game with KMS, the plugin converts it to SDR itself, easing off bright parts instead of clipping them so highlights keep their detail and color. PipeWire records the screen as gamescope has already converted it to SDR.

- **HDR Peak Brightness**: Set it to the game's own HDR peak brightness. The default is the connected display's peak brightness.
- **Keep HDR Highlights**: When on, everything records a little darker, but bright parts lose less detail.
- **HDR left on for an external monitor**: Non-HDR games and the Steam UI are also sent as an HDR signal, but they record with normal brightness and color, as if HDR were off. On a monitor gamescope does not treat as wide gamut, their colors differ from the original instead; the panel then shows a warning and an **Open HDR Settings** button.
- **Built-in HDR screens on other devices**: The plugin reads the screen's HDR mode from gamescope's settings and converts to match. Not tested on devices other than Steam Deck OLED.

## Troubleshooting

| Symptom | What to try |
|---|---|
| "KMS capture got no picture from this display" | Switch **Capture Method** to **PipeWire**. |
| "Can't save to that folder", "The save folder's drive was not found", or recording does not start | Check that the microSD card or USB drive is connected, or press **Use Default Folder**. |
| "The save folder's drive was disconnected, so recording stopped" | Connect it again (press **Mount Again** if needed). The recording so far is saved as `Recording_<date-time>_recovered.mp4`. |
| The game and Steam close when a PipeWire recording ends | Switch **Capture Method** to **KMS**. |
| MangoHud is missing from PipeWire recordings | PipeWire does not record MangoHud. Use **KMS**. |
| The mouse cursor is missing from PipeWire recordings | PipeWire only records a cursor the game draws itself. Use **KMS** to record the cursor. |
| KMS recording colors differ from what you saw on screen | **Record Original Colors** records the game's original colors without your display settings (color vibrancy, color temperature, night mode, and so on), so it may look different from your panel. Turn the option off to record your display settings too. |
| "10-bit HDR capture did not start on this device, so HDR games record in 8-bit" | Meanwhile HDR games record in 8-bit. Debanding smooths stepped bands in skies and dark gradients, but some may remain. Press **Retry 10-bit** to try again on the next HDR recording. |
| "Recording stopped unexpectedly" | Capture was cut off partway, for example because gamescope restarted. The part recorded so far was saved. |
| The plugin or Decky closed while recording | The next time the plugin starts, it restores your display settings and saves what was left of the recording as `Recording_<date-time>_recovered.mp4`. |

## Known Limitations

- HDR recording with KMS uses RADV's experimental Vulkan H.264 encoder. SteamOS updates may change how it behaves.
- Tested on Steam Deck OLED (SteamOS 3.9) and a few external monitors. Other devices and displays may behave differently.
- While recording with KMS, gamescope's forced composition may lower performance slightly.
- FAT32 drives cannot hold recordings over 4 GB.
- Pulling out the save folder's drive while recording can lose or damage part of the recording.

## How It Works and Privacy

The plugin records with the ffmpeg and GStreamer included in SteamOS. Video and audio are recorded by separate processes and then joined into one MP4. KMS capture needs root, so the plugin runs as root; audio and microphone recording, PipeWire capture, joining the files, and copying or moving recordings run as the regular user.

Recordings are saved only to the save folder on this device and are never sent anywhere. When you play one from the Recordings list, only that recording file is sent to the Steam UI, through an address reachable only from this device (127.0.0.1).

## License

MIT. See [LICENSE](LICENSE). `dist/index.js` bundles [@decky/api](https://github.com/SteamDeckHomebrew/loader-api) (LGPL-2.1); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

# 한국어

SteamOS 게임 모드 화면을 빠른 메뉴(Quick Access, `…` 버튼)에서 녹화하는 Decky Loader 플러그인입니다. 게임뿐 아니라 Steam UI와 빠른 메뉴, MangoHud와 알림까지 녹화할 수 있습니다. 화면 언어는 Steam 언어를 따릅니다(한국어, 그 외 언어는 영어).

## 특징과 장점

- **화면 전체를 그대로 녹화**: UI, 오버레이, 커서까지 화면에 보이는 모든 것을 캡처카드 없이 기기 하나로 녹화합니다.
- **HDR 게임도 원래 느낌 그대로**: 밝은 부분과 색을 살려 SDR 영상으로 녹화합니다.
- **Steam 안에서 녹화부터 재생까지**: 빠른 메뉴에서 녹화하고, 녹화 목록에서 게임패드로 바로 재생합니다.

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
2. **녹화 시작**을 누릅니다. 녹화 카드에 경과 시간이 표시됩니다.
3. 다시 빠른 메뉴를 열고 **중지하고 저장**을 누릅니다.
4. 녹화는 `~/Videos/ScreenRecorder`(변경 가능)에 `Recording_날짜시간_방식.mp4`로 저장됩니다.

## 캡처 방식

**캡처 방식** 드롭다운에서 고릅니다. 기본은 KMS입니다.

| 방식 | 녹화 범위 | 참고 |
|---|---|---|
| **KMS** | 화면 전체 (마우스 커서, 오버레이 포함) | 녹화하는 동안 gamescope 강제 합성을 켭니다. |
| **PipeWire** | 게임, Steam UI, 빠른 메뉴, 알림 | 녹화를 끝낼 때 드물게 gamescope가 충돌할 수 있습니다. 실제 사용 테스트에서는 발생하지 않았습니다. |

## 설정

**녹화 시작 시 메뉴 닫기** (기본 꺼짐): 녹화를 시작할 때 빠른 메뉴를 바로 닫습니다.

**원본 색으로 녹화** (KMS, 기본 켜짐): 녹화하는 동안만 무라 보정, 채도, 색온도, 야간 모드를 원래대로 돌려 게임의 원래 색으로 녹화하고, 끝나면 되돌립니다. 채도는 연결된 화면의 색역에 맞춰 바꿉니다. 녹화하는 동안 화면 색이 달라 보일 수 있습니다. 화면에 따라 적용할 수 없으면 옵션이 보이지 않습니다.

**화질** (기본 높음): Steam 게임 녹화와 같은 프리셋(가장 높음, 높음, 중간, 낮음)을 씁니다. **직접 설정**을 고르면 해상도와 관계없이 2–50 Mbps 중에서 비트레이트를 정합니다.

**프레임 레이트** (기본 60 FPS): 30 FPS로 낮추면 녹화 부담이 줄어듭니다. 해상도는 화면을 따릅니다.

**마이크 녹음** (기본 꺼짐): 기본 입력 장치를 함께 녹음합니다.

- **모노로 녹음** (기본 켜짐): 마이크 채널을 하나로 합쳐 양쪽에서 똑같이 들리게 합니다.
- **별도 트랙으로 저장** (기본 꺼짐): 게임 소리와 섞지 않고 두 번째 오디오 트랙으로 저장합니다.

**저장 위치 변경**: 드라이브(내장, microSD, USB)를 고른 뒤 폴더를 고릅니다. 게임 모드가 마운트하지 않는 exFAT 같은 드라이브도 알아서 마운트합니다. **기본 위치로 되돌리기**로 `~/Videos/ScreenRecorder`로 돌아갑니다.

**최근 녹화**: 마지막 녹화를 누르면 바로 재생합니다.

**녹화 목록**: 저장 위치의 녹화를 썸네일과 함께 보여 줍니다. 녹화를 고르면 재생합니다. 메뉴 버튼(☰)이나 재생 화면의 **옵션**으로 복사, 이동, 삭제합니다. 별도 트랙으로 저장한 마이크 소리는 재생되지 않습니다.

## HDR

KMS로 HDR 게임을 녹화하면 플러그인이 SDR로 변환하며, 밝은 부분을 잘라 내지 않고 부드럽게 줄여 하이라이트의 단계와 색을 살립니다. PipeWire는 gamescope가 SDR로 바꾼 화면을 그대로 녹화합니다.

- **HDR 최대 밝기**: 게임의 HDR 최대 밝기 설정과 같게 맞춥니다. 기본값은 연결된 화면의 최대 밝기입니다.
- **HDR 하이라이트 보존**: 켜면 전체가 조금 어두워지는 대신 밝은 부분이 덜 뭉개집니다.
- **외부 모니터에서 HDR을 켜 둔 경우**: HDR이 아닌 게임과 Steam 화면도 HDR 신호로 나가지만, HDR을 끈 것처럼 정상적인 밝기와 색으로 녹화합니다. 다만 gamescope가 광색역으로 보지 않는 모니터에서는 원본과 다른 색으로 녹화되며, 이때 패널에 경고와 **HDR 설정 열기** 버튼이 나옵니다.
- **다른 기기의 내부 HDR 화면**: gamescope 설정에서 화면의 HDR 방식을 읽어 맞게 변환합니다. Steam Deck OLED 외의 기기에서는 확인하지 못했습니다.

## 문제 해결

| 증상 | 해 볼 것 |
|---|---|
| "KMS 캡처가 이 화면의 영상을 받지 못했습니다" | 캡처 방식을 **PipeWire**로 바꿔 녹화합니다. |
| "그 폴더에는 저장할 수 없습니다", "저장 위치 드라이브를 찾을 수 없습니다" 또는 녹화가 시작되지 않음 | microSD 카드나 USB 드라이브가 연결되어 있는지 확인하거나 **기본 위치로 되돌리기**를 누릅니다. |
| "저장 위치 드라이브 연결이 끊겨 녹화가 중단되었습니다" | 다시 연결합니다(필요하면 **다시 마운트**). 그때까지의 녹화는 `Recording_날짜시간_recovered.mp4`로 저장됩니다. |
| PipeWire 녹화를 끝낼 때 게임과 Steam이 꺼짐 | 캡처 방식을 **KMS**로 바꿉니다. |
| PipeWire 녹화에 MangoHud가 안 나옴 | PipeWire는 MangoHud를 녹화하지 않습니다. **KMS**를 씁니다. |
| PipeWire 녹화에 마우스 커서가 안 나옴 | 게임 화면에 직접 그리는 커서가 아니면 PipeWire에는 녹화되지 않습니다. 커서까지 녹화하려면 **KMS**를 씁니다. |
| KMS 녹화 색이 화면에서 본 것과 다름 | **원본 색으로 녹화**를 켜면 화면 설정(채도, 색온도, 야간 모드 등)을 뺀 게임의 원래 색으로 녹화하므로, 패널 특성에 따라 화면과 다르게 보일 수 있습니다. 화면 설정까지 녹화하려면 이 옵션을 끕니다. |
| "10비트 HDR 녹화를 시작하지 못해 HDR 게임을 8비트로 녹화합니다" | 그동안은 8비트로 녹화하며, 하늘이나 어두운 그라데이션의 계단 무늬는 디밴딩으로 줄이지만 조금 남을 수 있습니다. **10비트 다시 시도**를 누르면 다음 HDR 녹화에서 다시 시도합니다. |
| "녹화가 예기치 않게 중단되었습니다" | gamescope가 다시 시작되는 등 캡처가 도중에 끊긴 경우입니다. 그때까지 녹화된 부분은 저장되어 있습니다. |
| 녹화 중 플러그인이나 Decky가 꺼짐 | 다음에 플러그인이 시작될 때 화면 설정을 되돌리고, 남은 녹화를 `Recording_날짜시간_recovered.mp4`로 저장합니다. |

## 알려진 제한

- KMS로 HDR을 녹화할 때는 RADV의 실험 기능인 Vulkan H.264 인코더를 사용합니다. SteamOS 업데이트로 동작이 달라질 수 있습니다.
- Steam Deck OLED(SteamOS 3.9)와 외부 모니터 몇 대에서 확인했습니다. 다른 기기와 화면에서는 동작이 다를 수 있습니다.
- KMS 녹화 중에는 gamescope 강제 합성 때문에 성능이 조금 떨어질 수 있습니다.
- FAT32 드라이브에는 4GB가 넘는 녹화를 담을 수 없습니다.
- 녹화 중 저장 위치 드라이브를 뽑으면 녹화 일부가 사라지거나 손상될 수 있습니다.

## 작동 방식과 개인정보

SteamOS에 포함된 ffmpeg와 GStreamer로 녹화합니다. 영상과 소리는 별도 프로세스로 녹화한 뒤 하나의 MP4로 합칩니다. KMS 캡처에 root 권한이 필요해 플러그인이 root로 실행되며, 소리와 마이크 녹음, PipeWire 캡처, 파일 합치기, 녹화 복사와 이동은 일반 사용자 권한으로 실행합니다.

녹화 파일은 이 기기의 저장 위치에만 저장하고 외부로 보내지 않습니다. 녹화 목록에서 재생할 때는 이 기기 안에서만 접속되는 주소(127.0.0.1)로 녹화 파일만 Steam 화면에 보냅니다.

## 라이선스

MIT. [LICENSE](LICENSE)를 참고하세요. `dist/index.js`에 묶인 [@decky/api](https://github.com/SteamDeckHomebrew/loader-api)(LGPL-2.1)는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 있습니다.
