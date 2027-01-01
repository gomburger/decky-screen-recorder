# Recording Performance

[한국어](performance.ko.md)

How much does recording slow your game down? Measured with Screen Recorder 1.2.0 on a Steam Deck OLED's built-in display, with SteamOS 3.10 and the performance overlay on. 1.3.0 [costs the same](#compared-with-earlier-versions), and its new **Game Only** option for replays [costs less](#replays-of-the-game-only).

## In Short

- **A heavy game loses about 3–4% of its frame rate.** That was Cyberpunk 2077, with either capture method.
- **A light game does not slow down.** Placid Plastic Duck Simulator stayed at 90 FPS.
- **Steam's built-in recording costs more.** It took 6.9% of the frame rate in Cyberpunk 2077.
- **HEVC, HDR and Instant Replay do not lower the frame rate any further.**
- **No frame of the video goes missing.** KMS and PipeWire recordings were a steady 60 FPS.

**Which method to choose:** KMS, the default, suits most people. It loses the least when a game fills the GPU. PipeWire is about as good in Cyberpunk 2077 and uses slightly less CPU there.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="performance-en-dark.svg">
  <img src="performance-en-light.svg" alt="Two bar charts. CPU used by recording in Cyberpunk 2077 HDR, with gamescope's extra CPU hatched beside it: KMS 18% and 0%, PipeWire 16% and 1.5%, Steam's recording 27% and 4.5%. Frame rate lost when the GPU is full: KMS 4.3%, PipeWire 7.2%, Steam's recording 10.6%.">
</picture>

These are averages. The slowest moments lose more: in Cyberpunk 2077 the 10% low dropped 8–18% with KMS and PipeWire, and 29% with Steam's recording. All the values are in the tables below.

## Real Games

How to read the tables:

- **CPU** counts one core as 100%.
- **Recording CPU** is what the recording's own processes use, sound included.
- **Extra gamescope CPU** is how much more gamescope uses while recording. PipeWire and Steam's recording make it draw a copy of every frame ([Where the Cost Comes From](#where-the-cost-comes-from)).
- **Recording + gamescope** adds the two, and is the fairest way to compare the methods' CPU use.
- **Bold** marks the best of the recording methods. Where the difference is within measurement error, nothing is marked.

### Cyberpunk 2077

The game's own benchmark (65 seconds), repeated for each state. The game keeps the APU at its 15 W power limit, so the cost of recording shows up in the frame rate and not in power.

**HDR**, with KMS converting it to SDR, which is the default. Recording it in HDR is under [HEVC, HDR and Instant Replay](#hevc-hdr-and-instant-replay).

| | Not recording | KMS | PipeWire | Steam recording |
|---|---|---|---|---|
| Average FPS | 47.7 | 45.7 (−4.0%) | 45.8 (−3.9%) | 44.4 (−6.9%) |
| 10% low FPS | 44 | 36 | 37 | 31 |
| Recording CPU | | 18% | **16%** | 27% |
| Extra gamescope CPU | | **0%** | +1.5% | +4.5% |
| Recording + gamescope | | 18% | 17% | 32% |

**SDR**, where Steam's recording was not measured:

| | Not recording | KMS | PipeWire |
|---|---|---|---|
| Average FPS | 47.9 | 46.6 (**−2.7%**) | 45.9 (−4.0%) |
| 10% low FPS | 44 | **40** | 38 |
| Recording CPU | | 18% | **16%** |
| Extra gamescope CPU | | **0%** | +1.5% |
| Recording + gamescope | | 18% | 17% |

The 10% low is the frame rate that 90% of the frames reach. The 1% low was 30 FPS in every state, with or without a recording.

### Placid Plastic Duck Simulator

A light game that runs at the display's 90 Hz. Measured for 30 seconds at a time from a fixed view.

| | Not recording | KMS | PipeWire | Steam recording |
|---|---|---|---|---|
| Average FPS | 90 | 90 | 90 | 90 |
| 1% low FPS | 79 | 79 | 80 | 80 |
| APU power | 8.4 W | **+0.5 W** | +0.7 W | +1.0 W |
| Recording CPU | | **15%** | **15%** | 25% |
| Extra gamescope CPU | | **+0.4%** | +3.8% | +10.9% |
| Recording + gamescope | | **15%** | 18% | 36% |

## Synthetic Loads

These are steadier than games, so smaller differences show. `vkmark` kept the GPU 99% busy, and then the CPU was filled as well.

| | KMS | PipeWire | Steam recording |
|---|---|---|---|
| GPU full: FPS | **−4.3%** | −7.2% | −10.6% |
| GPU full: 1% low FPS | **−8.8%** | −12.9% | −17.2% |
| GPU and CPU full: FPS | **−4.2%** | −10.0% | −15.9% |
| GPU and CPU full: CPU work done | −3.3% | −2.8% | −6.2% |
| Recording CPU | 12–14% | 12–15% | 22–27% |
| Extra gamescope CPU | **+0.4–0.6%** | +2.2–2.8% | +9.0–9.4% |
| Recording + gamescope | **12–15%** | 14–18% | 31–36% |

With both the GPU and the CPU full, the frame rate moved by up to 4% from run to run, so that load was measured twice and the table has the average. Its 1% lows moved too much to compare.

## HEVC, HDR and Instant Replay

What the options of KMS cost, next to recording in H.264 without them.

With the GPU full (`vkmark`):

| | FPS | Recording CPU |
|---|---|---|
| H.264 | −4.3% | 14% |
| HEVC | −3.9% | 14% |
| Instant Replay only (H.264) | −4.3% | 15% |
| HEVC, with Instant Replay on | −3.9% | 17% |

In Cyberpunk 2077 HDR:

| | FPS | Recording CPU |
|---|---|---|
| Convert to SDR (H.264) | −4.0% | 18% |
| Record in HDR (HEVC) | −3.5% | 19% |
| Record in HDR, with Instant Replay on | −3.3% | 22% |

- **HEVC and HDR** cost the GPU no more than H.264 does, although an HDR recording has 25% more bitrate.
- **Instant Replay** costs as much as a normal recording. A recording begun while it is on is made from the same capture, so nothing is captured or encoded twice. It was set to 5 minutes, kept on the SSD.
- **Steam's background recording**, the counterpart of Instant Replay, cost as much as its manual one: −10.7% with the GPU full and 24% CPU. Leaving Steam's manual recording turned on without recording cost nothing.

### Replays of the Game Only

With **Game Only** (1.3.0 and later), a replay leaves out the performance overlay, Steam menus and notifications, so there is less to draw for it. Measured with 1.3.0, with only Instant Replay on and the performance overlay showing:

| | Whole screen | Game only |
|---|---|---|
| KMS, GPU full: FPS | −4.4% | **−3.2%** |
| KMS, GPU full: 1% low FPS | −8.7% | **−4.9%** |
| PipeWire, GPU full: FPS | −7.2% | **−5.6%** |
| PipeWire, GPU full: 1% low FPS | −11.9% | **−9.5%** |
| KMS recording in HDR: background GPU job | −3.1% | **−2.3%** |

CPU and memory were the same either way.

## HDR Video

An HDR video (30 FPS) played while a GPU job ran in the background. The job's throughput stands in for a game's frame rate.

| | KMS, converted to SDR | KMS, recorded in HDR | PipeWire | Steam recording |
|---|---|---|---|---|
| Background GPU job | −2.8% | −3.0% | −2.9% | −5.6% |
| APU power | +0.8 W | +0.5 W | +0.5 W | +0.8 W |
| Recording CPU | 14% | 14% | **10%** | 28% |
| Extra gamescope CPU | **+0.4%** | **+0.4%** | +1.1% | +3.3% |
| Recording + gamescope | 14% | 14% | **11%** | 32% |

- **KMS** reads the game's HDR picture. It either converts it to SDR on the GPU, following the plugin's HDR settings, or keeps it as HDR10.
- **PipeWire and Steam recording** get a picture that gamescope has already converted to SDR.

## Performance Overlay

From SteamOS 3.10, PipeWire recordings show the performance overlay, and drawing it into them costs more. Everything else in this report was measured with it on.

| | Overlay on | Overlay off |
|---|---|---|
| KMS, GPU full: FPS | −4.5% | −3.7% |
| KMS, GPU full: 1% low FPS | −8.5% | −2.9% |
| PipeWire, GPU full: FPS (measured with 1.1.0) | −7.6% | −5.4% |
| KMS recording in HDR: background GPU job | −2.8% | −2.2% |

## Repeated Frames

A 60 FPS video played on the 90 Hz display, and each recording (10 seconds, three of each) was checked for video frames that appear twice.

| | KMS | PipeWire | Steam recording |
|---|---|---|---|
| SDR | **0%** | 0–0.2% | 0–51% |
| HDR | **0%** | **0%** | 0–15% |

Steam's recording could show one frame twice and then skip the next, depending on when the recording started. Its files also have uneven frame times: each recording made under the loads above had hundreds of gaps longer than 20 ms, where an even 60 FPS has 16.7 ms. KMS and PipeWire had none.

## Memory

The system's used memory (total minus available) and the GPU memory that the driver reports, averaged over each run and compared with not recording. From the synthetic loads, the HDR video and Placid Plastic Duck Simulator:

| | KMS | PipeWire | Steam recording |
|---|---|---|---|
| System memory | +45–67 MiB | +69–89 MiB | **+18–34 MiB** |
| GPU memory in system RAM (GTT) | +17 MiB | +30–32 MiB | **+4–7 MiB** |

- The process that records takes 55–62 MiB with KMS and 64–70 MiB with PipeWire, counting its share of the memory it has in common with others. With Instant Replay on as well it is still one process, and takes no more. While not recording, the plugin takes about 45 MiB.
- Video memory (VRAM) rose by about 25–45 MiB with KMS and 5–22 MiB with PipeWire. It moved by about as much between runs, so take this as a rough figure.
- In Cyberpunk 2077 the system memory moved more between runs than any recording uses, so it is left out.
- Steam records inside its client, which is running anyway. The plugin starts its own process for the picture and the sound.
- Memory does not grow during long recordings (checked over 30-minute recordings, and over 3 hours of Instant Replay).

## Where the Cost Comes From

**KMS** reads the layers that the display hardware shows (the game, and overlays such as Steam's menus and the performance overlay) and combines them on the GPU for the recording only. It does this when a new frame of the game reaches the screen, so each game frame is recorded once. gamescope keeps handing the game straight to the display, as it does when nothing records. Some rare pictures, such as video in the NV12 format, cannot be read this way. Then KMS turns on gamescope's forced composition and keeps it on until the recording ends, even after that picture is gone. Forced composition combines every frame on the GPU. By itself it cost 7.2% of the frame rate with the GPU full (measured with 0.13.0).

**PipeWire and Steam recording** leave the screen as it is, but gamescope draws a second copy of every frame for the recording, which shows in gamescope's CPU and GPU use. PipeWire hands that copy straight to the GPU's encoder. Steam's recording encodes it inside the `steam` process.

## Compared with Earlier Versions

**1.3.0 costs the same as 1.2.0, and PipeWire uses less memory.** 1.3.0 was measured on the same system three days later, with the synthetic load that fills the GPU, the HDR video and the repeated frames, but not with games:

| | KMS<br>1.2.0 | KMS<br>1.3.0 | PipeWire<br>1.2.0 | PipeWire<br>1.3.0 |
|---|---|---|---|---|
| GPU full: FPS | −4.3% | −4.4% | −7.2% | −7.1% |
| HDR video: background GPU job | −2.8% | −2.8% | −2.9% | −2.9% |
| Recording CPU: GPU full | 14% | 14% | 15% | 14% |
| Memory of the process that records: GPU full | 61 MiB | 61 MiB | 70 MiB | **58 MiB** |
| Repeated frames | 0% | 0–0.2% | 0–0.2% | 0% |

1.1.1 was measured with the same tests on the same system, right before 1.2.0. **Nothing changed beyond measurement error.**

<details>
<summary>1.1.1 and 1.2.0 side by side</summary>

| | KMS<br>1.1.1 | KMS<br>1.2.0 | PipeWire<br>1.1.1 | PipeWire<br>1.2.0 |
|---|---|---|---|---|
| Cyberpunk 2077 SDR: FPS | −2.9% | −2.7% | −4.6% | −4.0% |
| Cyberpunk 2077 HDR: FPS | −4.1% | −4.0% | −4.3% | −3.9% |
| GPU full: FPS | −4.3% | −4.3% | −7.2% | −7.2% |
| GPU and CPU full: FPS | −3.9% | −4.2% | −11.0% | −10.0% |
| GPU and CPU full: CPU work done | −3.2% | −3.3% | −2.7% | −2.8% |
| HDR video: background GPU job | −3.1% | −2.8% | −2.9% | −2.9% |
| Recording CPU: GPU full | 14% | 14% | 15% | 15% |
| Recording CPU: Cyberpunk 2077 HDR | 19% | 18% | 16% | 16% |
| System memory: GPU full | +58 MiB | +59 MiB | +76 MiB | +69 MiB |

</details>

Since the [report for 1.0.0-beta.1](https://github.com/gomburger/decky-screen-recorder/blob/v1.1.1/docs/performance.md), which compares it with 0.13.0:

- **Recording uses less memory.** It was 86–105 MiB with KMS and 108–127 MiB with PipeWire. From 1.1.0 the picture and the sound are recorded in one process.
- **PipeWire loses more with the GPU full** (5.5% before), because SteamOS 3.10 draws the performance overlay into its recordings.
- **Recording CPU is a little higher in Cyberpunk 2077** (15% before with KMS, 13% with PipeWire). In a short test with the GPU full, 1.1.0 used 1–2% more than 1.0.1, as the plugin now records the sound itself.
- That report was made with SteamOS 3.9 and another version of Proton, so compare only the changes from not recording, not the frame rates.

## How It Was Measured

Each recording method was measured at least three times, in turns with not recording, and compared with the runs without recording just before and after it.

<details>
<summary>Device, settings and method in full</summary>

- **When**: 2026-12-29 and 30, and 1.3.0 on 2027-01-01, each version after a restart.
- **Device and software**: Steam Deck OLED, built-in display at 90 Hz, 1280×800, Steam's HDR on, plugged in. SteamOS 3.10.3 (kernel 7.3.9, Mesa 26.1.2), gamescope 3.17.2, FFmpeg 9.0.2, Steam client beta. The games ran on GE-Proton11-20.
- **Recording settings**: 60 FPS, quality Ultra (12 Mbps, 15 Mbps when recording in HDR), no maximum height, H.264 except where noted, sound in AAC at 160 kbps, no microphone. Steam's recording used the same quality and frame rate, in manual mode except where noted.
- **Runs**: at least 4 without recording and 3 of each recording method, in mixed order. Each change is against the runs without recording before and after it, so slow changes in heat or scene matter less.
- **Length**: 30 seconds per run for the synthetic loads, the HDR video and Placid Plastic Duck Simulator. The Cyberpunk 2077 benchmark takes 65 seconds.
- **Frame rate**: for Cyberpunk 2077, the frame times its benchmark saves. For the rest, a MangoHud log with the overlay made invisible.
- **CPU**: the sum of the recording's processes and the plugin. Steam records inside the `steam` process, so its figure is that process's increase. The sound server's increase is left out. The extra gamescope CPU is measured the same way, as the gamescope processes' increase over the runs without recording.
- **Memory**: read every 0.25 seconds.
- **Cyberpunk 2077**: 1280×800 with FSR upscaling. Ray tracing, frame generation and VSync were off. Run with `RADV_EXPERIMENTAL=transfer_queue`, with and without a recording. Without this option the benchmark now and then stalls for half a second, because the GPU driver misses a completion signal. It did not change the average frame rate (47.1 FPS with it, 47.0 without), and no run of this measurement stalled.
- **Placid Plastic Duck Simulator**: lowest graphics settings, cinematic camera off.

</details>

## Limitations

- 1.3.0 was not measured with games, with the CPU full, or recording in HEVC without HDR.
- One device, its built-in display and two games. External displays and battery life were not measured.
- Steam's recording was not measured in Cyberpunk 2077 in SDR.
- SteamOS 3.9 was not measured with this version.
- In Placid Plastic Duck Simulator the last 4 of 21 runs are left out. The game itself had slowed to about 80 FPS by then, without a recording too. That leaves two runs of Steam's recording.
- KMS with forced composition, used only for the rare pictures above, was not measured again.
