#!/usr/bin/env python3
"""Build a silent demo video (demo/continuity-desk-demo.mp4) from recorded terminal output
and the local trace-waterfall replays. Replace or supplement with a screen recording that
shows the Sentry UI once a Sentry DSN is configured."""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "demo"
FRAMES = OUT / "frames"
W, H = 1280, 720
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def font(size: int, bold: bool = False):
    return ImageFont.truetype(FONT_B if bold else FONT, size)


def title_card(title: str, lines: list[str]) -> Image.Image:
    img = Image.new("RGB", (W, H), "#0f172a")
    d = ImageDraw.Draw(img)
    d.text((70, 200), title, font=font(44, True), fill="#f8fafc")
    y = 290
    for ln in lines:
        d.text((70, y), ln, font=font(24), fill="#cbd5e1")
        y += 40
    return img


def terminal_frames(text: str, header: str) -> list[Image.Image]:
    lines: list[str] = []
    for raw in text.splitlines():
        lines.extend(textwrap.wrap(raw, 118) or [""])
    frames = []
    step = 2
    for end in range(step, len(lines) + step, step):
        img = Image.new("RGB", (W, H), "#111827")
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, W, 44], fill="#1f2937")
        d.text((16, 10), header, font=font(20, True), fill="#e5e7eb")
        visible = lines[:end][-30:]
        y = 60
        for ln in visible:
            color = "#f87171" if "ERROR" in ln else ("#86efac" if "[tool]" in ln else "#e5e7eb")
            if "Parsed issues" in ln:
                color = "#fde68a"
            d.text((16, y), ln, font=font(17), fill=color)
            y += 21
        frames.append(img)
    return frames


def image_frame(path: Path, caption: str) -> Image.Image:
    img = Image.new("RGB", (W, H), "#ffffff")
    src = Image.open(path).convert("RGB")
    src.thumbnail((W - 40, H - 80))
    img.paste(src, ((W - src.width) // 2, 60 + (H - 80 - src.height) // 2))
    d = ImageDraw.Draw(img)
    d.text((20, 16), caption, font=font(22, True), fill="#111827")
    return img


def main() -> None:
    FRAMES.mkdir(parents=True, exist_ok=True)
    for f in FRAMES.glob("*.png"):
        f.unlink()
    seq: list[tuple[Image.Image, float]] = []
    seq.append((title_card("Continuity Desk", [
        "A traced two-agent script-continuity checker",
        "Supervisor -> handoff -> Continuity Checker",
        "Model: Qwen2.5-3B-Instruct (open weights, llama.cpp, local, $0)",
        "Tracing: sentry-sdk 3.x manual gen_ai.* spans",
    ]), 4))
    for profile in ("buggy", "fixed"):
        txt = (OUT / f"terminal-{profile}.txt").read_text()
        seq.append((title_card(f"Run: {profile} profile", [
            "Script: Rainy Night Delivery",
            "Planted error: Mei leaves her red umbrella in Scene 2,",
            "then uses a red umbrella in Scene 5.",
        ]), 3))
        tf = terminal_frames(txt, f"python -m continuity_desk --profile {profile} --followup")
        for i, fr in enumerate(tf):
            seq.append((fr, 0.7 if i < len(tf) - 1 else 5))
        seq.append((image_frame(ROOT / "results" / f"waterfall-{profile}-rainy_night_delivery.png",
                                f"Trace waterfall ({profile}) - local replay of recorded Sentry envelopes"), 7))
    seq.append((title_card("Before vs after", [
        "buggy: 3 broken read_scene calls, preview-truncated evidence,",
        "       handoff notes cut 112 -> 60 chars, wrong report [1, 2]",
        "fixed: 0 tool errors, full evidence, correct report [2, 5]",
        "See the Sentry UI screenshots in the DEV post.",
    ]), 6))
    concat = OUT / "concat.txt"
    with concat.open("w") as fh:
        for i, (img, dur) in enumerate(seq):
            p = FRAMES / f"f{i:04d}.png"
            img.save(p)
            fh.write(f"file '{p}'\nduration {dur}\n")
        fh.write(f"file '{FRAMES / f'f{len(seq) - 1:04d}.png'}'\n")
    out = OUT / "continuity-desk-demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat),
                    "-vf", "fps=10,format=yuv420p", str(out)], check=True)
    print(out)


if __name__ == "__main__":
    main()
