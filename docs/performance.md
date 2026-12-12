# Recording Performance

[한국어](performance.ko.md)

How much does recording slow your game down? Measured with Screen Recorder 0.13.0 on a Steam Deck OLED's built-in display.

## In Short

- **A game that fills the GPU loses about 6–12% of its frame rate.** In Cyberpunk 2077 it was 6–7% with both KMS and PipeWire, with no measurable difference between the two.
- **A light game does not slow down.** Placid Plastic Duck Simulator stayed at 90 FPS with every method. Only power went up, by 0.5–0.9 W.
- **KMS is the lightest method.** Recording takes less CPU than with PipeWire or Steam's built-in recording, and it cost less of the frame rate under synthetic loads.
- **HDR recording got lighter.** KMS uses less than half the CPU of the earlier way, which copied frames through the CPU, and takes 4.0% of GPU throughput instead of 12.5%.
- **Recordings are 60 FPS.** Every KMS and PipeWire recording was saved without missing frames.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="performance-en-dark.svg">
  <img src="performance-en-light.svg" alt="Two bar charts. CPU used by recording in a light game: KMS 10%, PipeWire 26%, Steam's recording 27%. Frame rate lost when the GPU is full: KMS 7.6%, PipeWire 10.6%, Steam's recording 10.5%.">
</picture>

These are averages. Under the synthetic load that fills the GPU, 1% lows dropped more with KMS (−24%, against −18% with PipeWire and Steam). All the values are in the tables below.

## Real Games

In the tables of this document, CPU counts one core as 100%. **Bold** marks the best of the recording methods. Where the difference is within measurement error, nothing is marked.

### Cyberpunk 2077

The game's own benchmark (65 seconds), repeated for each state. The GPU was about 96% busy and the APU sat at its 15 W power limit, so power did not change and the cost of recording shows up in the frame rate.

| | Not recording | Forced composition only | KMS | PipeWire |
|---|---|---|---|---|
| SDR: average FPS | 46.7 | 44.9 (−3.9%) | 43.6 (−6.7%) | 43.5 (−7.0%) |
| SDR: 1% low FPS | 32 | 31 | 31 | 31 |
| SDR: recording CPU | | | **11%** | 25% |
| HDR: average FPS | 46.5 | 44.5 (−4.5%) | 43.7 (−6.3%) | 43.4 (−6.5%) |
| HDR: 1% low FPS | 32 | 31 | 31 | 30 |
| HDR: recording CPU | | | **15%** | 25% |

### Placid Plastic Duck Simulator

A light game that runs at the display's 90 Hz. Measured for 30 seconds at a time from a fixed view.

| | Not recording | Forced composition only | KMS | PipeWire | Steam recording |
|---|---|---|---|---|---|
| Average FPS | 90 | 90 | 90 | 90 | 90 |
| 1% low FPS | 78 | 76 | 76 | 75 | 74 |
| APU power | 7.7 W | +0.4 W | **+0.5 W** | +0.8 W | +0.9 W |
| Recording CPU | | | **10%** | 26% | about 27% |

## Synthetic Loads

These are steadier than games, so smaller differences show. `vkmark` kept the GPU 99% busy, and then the CPU was filled as well.

| | Forced composition only | KMS | PipeWire | Steam recording |
|---|---|---|---|---|
| GPU full: FPS | −7.2% | **−7.6%** | −10.6% | −10.5% |
| GPU full: 1% low FPS | −24% | −24% | **−18%** | **−18%** |
| GPU and CPU full: FPS | −8.0% | **−8.4%** | −11.6% | −12.1% |
| GPU and CPU full: CPU work done | 0% | **−2.8%** | −5.6% | −7.0% |
| Recording CPU | | **7–8%** | 22–24% | 25–27% |

KMS lost the least average frame rate, but under this load its slow frames got slower than with PipeWire and Steam. Forced composition alone does the same, so that is the cause rather than the recording.

Forced composition runs 90 times a second, once per screen refresh. This load runs at about 220 FPS, so only the frames that overlap a composition are delayed and the rest are not. That lowers the 1% low much more than the average. Even so, the 1% low frames took about 8.5 ms, less than one refresh of a 90 Hz display (11.1 ms). Cyberpunk 2077 did not show this difference, probably because a game slower than the refresh rate has nearly every frame overlap a composition, which spreads the cost evenly.

## HDR Recording

An HDR video (30 FPS) played while a GPU job ran in the background. The job's throughput stands in for a game's frame rate.

| | Forced composition only | KMS | KMS (earlier way) | PipeWire | Steam recording |
|---|---|---|---|---|---|
| Background GPU job | −2.2% | **−4.0%** | −12.5% | −5.6% | −5.3% |
| APU power | +0.2 W | +0.7 W | +1.2 W | +0.7 W | +0.6 W |
| Recording CPU | | **15%** | 34% | 27% | about 31% |

- **The earlier way** copies each frame to system memory and back to the GPU to convert it to SDR. Versions up to 0.12.1 used it. It is now used only if the new way fails.
- **The current way** reads the screen's buffer on the GPU, then converts and encodes it there.
- **PipeWire and Steam recording** get a picture that gamescope has already converted to SDR.

## Where the Cost Comes From

**Most of the cost of KMS is forced composition.** Normally gamescope hands the game's picture straight to the display hardware. While KMS records, gamescope combines every frame on the GPU, so that the picture also holds things like the performance overlay. "Forced composition only" in the tables turns on just that, without recording. The difference from KMS is the cost of the recording itself.

**PipeWire and Steam recording** leave the screen as it is, but gamescope draws a second copy of every frame for the recording. PipeWire recordings also take that copy through the CPU, which adds to their CPU use.

If gamescope was composing anyway, as with a 16:9 game in scaling mode **Fill**, KMS adds almost nothing (−0.9% with 0.12.1).

## How It Was Measured

- **Device and settings**: Steam Deck OLED, built-in display at 90 Hz, 1280×800, plugged in, SteamOS 3.9.8, gamescope 3.16.30.2. Recordings were 60 FPS at 12 Mbps (Ultra), and Steam's recording used the same values in manual mode.
- **Runs**: 4–5 without recording and mostly 3–4 of each other state, in mixed order. Each change is against the runs without recording before and after it, so slow changes in heat or scene matter less.
- **Frame rate**: for Cyberpunk 2077, the frame times its benchmark saves. For the rest, a MangoHud log with the overlay made invisible.
- **CPU**: the sum of the recording's processes. Steam records inside the `steam` process, so its figure is that process's increase. Increases in gamescope and the sound server are left out.
- **Cyberpunk 2077**: 1280×800, FSR upscaling (OptiScaler), frame generation and VSync off.
- **Steam recording** was measured in a later session for the synthetic loads and HDR. KMS and PipeWire were measured again there, and their change in throughput was within 0.3 percentage points of the tables above.

## Limitations

- One device, its built-in display and two games. External displays and battery life were not measured.
- The Cyberpunk 2077 benchmark stalled for about half a second in 9 of 28 runs. It also happened without recording, and each time the kernel log showed the GPU driver missing a completion signal. Average FPS leaves the stalls out, and the 1% lows use only runs without one, so they are averages of 1 to 4 runs.
- When the game's frame rate differs from the refresh rate, as with a 60 FPS game on a 90 Hz display, KMS recordings may repeat frames. With a 90 FPS video, KMS and PipeWire both picked frames evenly.
