// Layer 6: the color test pattern.

import { Navigation, findSP } from "@decky/ui";

// A full-screen color test pattern over the Steam UI, to compare captures with
// known values. Drawn at the screen's real pixel size; tap or wait to close it.
const PATTERN_ID = "screen-recorder-test-pattern";
const PATTERN_SECONDS = 60;

function drawTestPattern(ctx: any, width: number, height: number) {
    const y = (v: number) => Math.round(v * height / 800);
    const bars = (top: number, bottom: number, level: number) => {
        const colors = [[1, 1, 1], [1, 1, 0], [0, 1, 1], [0, 1, 0], [1, 0, 1], [1, 0, 0], [0, 0, 1], [0, 0, 0]];
        colors.forEach(([r, g, b], n) => {
            ctx.fillStyle = `rgb(${r * level}, ${g * level}, ${b * level})`;
            const x0 = Math.round(n * width / colors.length);
            ctx.fillRect(x0, y(top), Math.round((n + 1) * width / colors.length) - x0, y(bottom) - y(top));
        });
    };
    const steps = (top: number, bottom: number, values: number[]) => {
        values.forEach((v: number, n: number) => {
            ctx.fillStyle = `rgb(${v}, ${v}, ${v})`;
            const x0 = Math.round(n * width / values.length);
            ctx.fillRect(x0, y(top), Math.round((n + 1) * width / values.length) - x0, y(bottom) - y(top));
        });
    };
    const ramp = (top: number, bottom: number, [r, g, b]: number[]) => {
        for (let x = 0; x < width; x++) {
            const v = Math.round(x * 255 / (width - 1));
            ctx.fillStyle = `rgb(${v * r}, ${v * g}, ${v * b})`;
            ctx.fillRect(x, y(top), 1, y(bottom) - y(top));
        }
    };
    bars(0, 180, 255);
    bars(180, 300, 191);
    steps(300, 420, Array.from({ length: 16 }, (_, n) => Math.round(n * 255 / 15)));
    steps(420, 500, Array.from({ length: 16 }, (_, n) => n * 2));
    steps(500, 580, Array.from({ length: 16 }, (_, n) => 225 + n * 2));
    ramp(580, 650, [1, 1, 1]);
    ramp(650, 700, [1, 0, 0]);
    ramp(700, 750, [0, 1, 0]);
    ramp(750, 800, [0, 0, 1]);
}

export function showTestPattern() {
    const win = findSP?.()?.window ?? window;
    const doc = win.document;
    doc.getElementById(PATTERN_ID)?.remove();
    const overlay = doc.createElement("div");
    overlay.id = PATTERN_ID;
    overlay.style.cssText = "position:fixed;inset:0;z-index:2147483647;background:#000;cursor:none;";
    const canvas = doc.createElement("canvas");
    const ratio = win.devicePixelRatio || 1;
    canvas.width = Math.round(win.innerWidth * ratio);
    canvas.height = Math.round(win.innerHeight * ratio);
    canvas.style.cssText = "width:100%;height:100%;display:block;image-rendering:pixelated;";
    drawTestPattern(canvas.getContext("2d"), canvas.width, canvas.height);
    overlay.append(canvas);
    let timer: any = null;
    const close = () => {
        clearTimeout(timer);
        overlay.remove();
    };
    overlay.addEventListener("pointerdown", close);
    timer = setTimeout(close, PATTERN_SECONDS * 1000);
    doc.body.append(overlay);
    Navigation?.CloseSideMenus?.();
}
