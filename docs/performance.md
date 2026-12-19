# Recording Performance

[한국어](performance.ko.md)

How much does recording slow your game down? Measured with Screen Recorder 1.0.0-beta.1 on a Steam Deck OLED's built-in display. To see what changed since 0.13.0, go to [Compared with 0.13.0](#compared-with-0130).

## In Short

- **A game that fills the GPU loses about 3–6% of its frame rate.** In Cyberpunk 2077 it was 3.4–4.5%, with KMS and PipeWire close together.
- **A light game does not slow down.** Placid Plastic Duck Simulator stayed at 90 FPS. Only power went up, by about 0.5 W.
- **It costs about half as much as Steam's built-in recording.** Under synthetic loads, Steam's recording took 11–12% of the frame rate and about twice the CPU, or two to three times once the extra work it gives gamescope is counted.
- **It is lighter than 0.13.0.** In Cyberpunk 2077 the frame rate lost went from 6.3–7.0% to 3.4–4.5%, and PipeWire uses about half the CPU it did.
- **Every frame of the game is kept once.** KMS and PipeWire recordings were 60 FPS without missing frames, and a 60 FPS video on the 90 Hz display was recorded without repeated frames.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="performance-en-dark.svg">
  <img src="performance-en-light.svg" alt="Two bar charts. CPU used by recording in a light game: KMS 14%, PipeWire 14%, Steam's recording 30%. Frame rate lost when the GPU is full: KMS 4.3%, PipeWire 5.5%, Steam's recording 10.7%.">
</picture>

These are averages. Under the synthetic loads, 1% lows dropped 5–10% with KMS and PipeWire and 9–17% with Steam's recording. All the values are in the tables below.

## Real Games

In the tables of this document, CPU counts one core as 100%. **Recording CPU** is the sum of the recording's own processes, sound included. **Extra gamescope CPU** is how much more gamescope used while recording. PipeWire and Steam's recording make gamescope draw a copy of every frame for them ([Where the Cost Comes From](#where-the-cost-comes-from)), so part of their cost shows up there and not in their own processes. **Recording + gamescope** adds the two, and is the fairest way to compare the methods' CPU use. **Bold** marks the best of the recording methods. Where the difference is within measurement error, nothing is marked.

### Cyberpunk 2077

The game's own benchmark (65 seconds), repeated for each state. The GPU was about 96% busy and the APU sat at its 15 W power limit, so power did not change and the cost of recording shows up in the frame rate.

| | Not recording | KMS | PipeWire |
|---|---|---|---|
| SDR: average FPS | 46.9 | 45.4 (**−3.4%**) | 44.9 (−4.3%) |
| SDR: 1% low FPS | 32 | 31 | 31 |
| SDR: recording CPU | | 15% | **13%** |
| SDR: extra gamescope CPU | | **0%** | +1% |
| HDR: average FPS | 46.4 | 44.5 (−4.2%) | 44.5 (−4.5%) |
| HDR: 1% low FPS | 32 | 31 | 30 |
| HDR: recording CPU | | 15% | **13%** |
| HDR: extra gamescope CPU | | **0%** | +1% |

Each run's change is taken against the not-recording runs just before and after it ([How It Was Measured](#how-it-was-measured)), so the same average FPS can show a slightly different change, as KMS and PipeWire do in HDR.

### Placid Plastic Duck Simulator

A light game that runs at the display's 90 Hz. Measured for 30 seconds at a time from a fixed view.

| | Not recording | KMS | PipeWire | Steam recording |
|---|---|---|---|---|
| Average FPS | 90 | 90 | 90 | 90 |
| 1% low FPS | 78 | 77 | 77 | 78 |
| APU power | 7.6 W | **+0.4 W** | **+0.5 W** | +1.0 W |
| Recording CPU | | **14%** | **14%** | 30% |
| Extra gamescope CPU | | **+0.5%** | +3.0% | +9.0% |
| Recording + gamescope | | **14.5%** | 17% | 39% |

## Synthetic Loads

These are steadier than games, so smaller differences show. `vkmark` kept the GPU 99% busy, and then the CPU was filled as well.

| | KMS | PipeWire | Steam recording |
|---|---|---|---|
| GPU full: FPS | **−4.3%** | −5.5% | −10.7% |
| GPU full: 1% low FPS | **−6.9%** | −10.0% | −17.3% |
| GPU and CPU full: FPS | **−4.7%** | −6.1% | −11.8% |
| GPU and CPU full: 1% low FPS | −8.3% | −4.6% | −8.9% |
| GPU and CPU full: CPU work done | **−2.8%** | −3.4% | −8.6% |
| Recording CPU | **11–13%** | 13–15% | 24–29% |
| Extra gamescope CPU | **+0.2–0.6%** | +2.6–2.9% | +9.3–12.1% |
| Recording + gamescope | **12–13%** | 16–18% | 36–38% |

With both the GPU and the CPU full, 1% lows changed by up to 3% from run to run, so their differences there are not marked.

## HDR Recording

An HDR video (30 FPS) played while a GPU job ran in the background. The job's throughput stands in for a game's frame rate.

| | KMS | PipeWire | Steam recording |
|---|---|---|---|
| Background GPU job | −2.6% | −3.1% | −5.2% |
| APU power | +0.7 W | +0.5 W | +0.7 W |
| Recording CPU | 13% | **11%** | about 31% |
| Extra gamescope CPU | **0%** | +0.9% | +3.3% |
| Recording + gamescope | 13% | **12%** | about 35% |

- **KMS** reads the game's HDR picture and converts it to SDR on the GPU, following the plugin's HDR settings.
- **PipeWire and Steam recording** get a picture that gamescope has already converted to SDR.

## Repeated Frames

A 60 FPS video played on the 90 Hz display, and each recording (10 seconds, three of each) was checked for video frames that appear twice.

| | KMS | PipeWire | Steam recording |
|---|---|---|---|
| SDR | **0%** | 0–0.2% | 0.4–45% |
| HDR | **0%** | 0–0.2% | 0–51% |

Steam's recording often showed one frame twice and then skipped the next, depending on when the recording started. Its files also have uneven frame times: in the HDR test, 24–216 of the gaps between frames were more than 1.5 frames long. KMS and PipeWire had none.

## Memory

The system's used memory (total minus available) and the GPU memory that the driver reports, averaged over each run and compared with not recording. From the synthetic loads and Placid Plastic Duck Simulator:

| | KMS | PipeWire | Steam recording |
|---|---|---|---|
| System memory | +86–105 MiB | +108–127 MiB | **+24–55 MiB** |
| GPU memory in system RAM (GTT) | +17–19 MiB | +29–32 MiB | **+5–10 MiB** |

- Video memory (VRAM) did not change beyond measurement error.
- In Cyberpunk 2077 the system memory moved by about 150 MiB between runs, more than any recording uses, so it is left out.
- Steam records inside its client, which is running anyway. The plugin starts its own processes for the picture and the sound.
- Memory does not grow during long recordings (checked over 30 minutes for system memory and over 5 minutes for GPU memory).

## Where the Cost Comes From

**KMS** reads the layers that the display hardware shows (the game, and overlays such as Steam's menus and the performance overlay) and combines them on the GPU for the recording only. It does this when a new frame of the game reaches the screen, so each game frame is recorded once. gamescope keeps handing the game straight to the display, as it does when nothing records. Some rare pictures, such as video in the NV12 format, cannot be read this way. Then KMS turns on gamescope's forced composition and keeps it on until the recording ends, even after that picture is gone. Forced composition combines every frame on the GPU and costs about as much as KMS did in 0.13.0.

**PipeWire and Steam recording** leave the screen as it is, but gamescope draws a second copy of every frame for the recording, which shows in gamescope's CPU and GPU use. PipeWire hands that copy straight to the GPU's encoder. Steam's recording encodes it inside the `steam` process.

## Compared with 0.13.0

The same device and the same tests, measured with 0.13.0 on 2026-12-12. Each value is the change from not recording in the same session.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="performance-compare-en-dark.svg">
  <img src="performance-compare-en-light.svg" alt="Two bar charts comparing 0.13.0 and 1.0.0. CPU used by recording in a light game: KMS 10% to 14%, PipeWire 26% to 14%. Frame rate lost in Cyberpunk 2077 SDR: KMS 6.7% to 3.4%, PipeWire 7.0% to 4.3%.">
</picture>

| | KMS<br>0.13.0 | KMS<br>1.0.0 | PipeWire<br>0.13.0 | PipeWire<br>1.0.0 |
|---|---|---|---|---|
| Cyberpunk 2077 SDR: FPS | −6.7% | **−3.4%** | −7.0% | **−4.3%** |
| Cyberpunk 2077 HDR: FPS | −6.3% | **−4.2%** | −6.5% | **−4.5%** |
| GPU full: FPS | −7.6% | **−4.3%** | −10.6% | **−5.5%** |
| GPU full: 1% low FPS | −24% | **−6.9%** | −18% | **−10.0%** |
| GPU and CPU full: FPS | −8.4% | **−4.7%** | −11.6% | **−6.1%** |
| GPU and CPU full: CPU work done | −2.8% | −2.8% | −5.6% | **−3.4%** |
| HDR: background GPU job | −4.0% | **−2.6%** | −5.6% | **−3.1%** |
| Light game: APU power | +0.5 W | +0.4 W | +0.8 W | **+0.5 W** |
| Recording CPU: light game | **10%** | 14% | 26% | **14%** |
| Recording CPU: Cyberpunk 2077 SDR | **11%** | 15% | 25% | **13%** |
| Recording CPU: HDR | 15% | 13% | 27% | **11%** |
| Extra gamescope CPU: light game | +1.6% | **+0.5%** | +8.2% | **+3.0%** |
| Repeated frames (60 FPS video, 90 Hz) | about 20% (SDR)<br>0 or about 50% (HDR) | **0%** | 3–12% | **0–0.2%** |

**What changed**

- **KMS no longer turns on forced composition.** In 0.13.0 most of its cost was forced composition: turning on just that cost 7.2% under the GPU-full load, against 7.6% for KMS. KMS now costs less than forced composition alone did.
- **KMS records when the game's frame changes.** 0.13.0 read the screen on a steady 60 Hz timer. On a 90 Hz display that timer drifts against the game's frames, so it read some frames twice and skipped others.
- **PipeWire no longer copies frames through the CPU.** That halved its CPU use and lowered gamescope's extra work.
- **KMS uses a little more CPU for SDR.** 0.13.0 recorded SDR with FFmpeg's screen capture, which fed the hardware encoder directly. The plugin now combines the layers itself. In exchange gamescope no longer combines every frame, and the frame rate loses less.
- Versions up to 0.12.1 copied each KMS HDR frame through the CPU. In the same HDR test with 0.13.0, that way cost 12.5% of the background job and 34% CPU.

**Differences in the conditions**

- SteamOS 3.9.8 → 3.9.9, a newer Steam client beta, and GE-Proton11-18 → 11-19 for the games. The kernel, Mesa, gamescope and FFmpeg were the same.
- Without recording, the games ran as before (Cyberpunk 2077 46.7 → 46.9 FPS in SDR, 46.5 → 46.4 in HDR, Duck 90 → 90). `vkmark` ran about 2% faster, so only changes from not recording are compared, not frame rates.
- Steam's recording, which did not change, measured nearly the same both times: GPU full −10.5 → −10.7%, GPU and CPU full −12.1 → −11.8%, HDR −5.3 → −5.2%, light game +0.9 → +1.0 W.
- In 0.13.0, Steam's recording was measured in a separate session. This time all the methods were measured together.

## How It Was Measured

- **Device and software**: Steam Deck OLED, built-in display at 90 Hz, 1280×800, plugged in. SteamOS 3.9.9 (kernel 7.2.15, Mesa 26.1.2), gamescope 3.16.30.2, Steam client beta. The games ran on GE-Proton11-19.
- **Recording settings**: 60 FPS, quality Ultra (12 Mbps), no maximum height, sound in AAC at 160 kbps. Steam's recording used the same quality and frame rate in manual mode.
- **Runs**: 4 without recording and 3 of each recording method, in mixed order. Each change is against the runs without recording before and after it, so slow changes in heat or scene matter less. One KMS run of Placid Plastic Duck Simulator was left out because a notification appeared.
- **Length**: 30 seconds per run for the synthetic loads and Placid Plastic Duck Simulator. The Cyberpunk 2077 benchmark takes 65 seconds.
- **Frame rate**: for Cyberpunk 2077, the frame times its benchmark saves. For the rest, a MangoHud log with the overlay made invisible.
- **CPU**: the sum of the recording's processes. Steam records inside the `steam` process, so its figure is that process's increase. The sound server's increase is left out. The extra gamescope CPU is measured the same way, as the gamescope processes' increase over the runs without recording.
- **Memory**: read every 0.25 seconds.
- **Cyberpunk 2077**: 1280×800, FSR upscaling (OptiScaler), frame generation and VSync off.

## Limitations

- One device, its built-in display and two games. External displays and battery life were not measured.
- The Cyberpunk 2077 benchmark stalled for about half a second 11 times in 10 of 20 runs. It also happened without recording, and each time the kernel log showed the GPU driver missing a completion signal. Average FPS and 1% lows leave the stalls out.
- In HDR, the first run of each state (one without recording, one KMS, one PipeWire) had about 35 frames slower than 40 ms. The HDR 1% lows leave those three runs out.
- KMS with forced composition, used only for the rare pictures above, was not measured again.
