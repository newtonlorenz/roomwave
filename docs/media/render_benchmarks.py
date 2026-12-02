"""Regenerate the README's chart from the published startup trial data."""

import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


OUTPUT = Path(__file__).resolve().parent
DATA = OUTPUT.parents[1] / "experiments" / "startup-results.json"

background = "#24141f"
white = "#fff6f1"
muted = "#dfcbd9"
coral = "#ff987b"
lilac = "#c5a6eb"

with DATA.open() as file:
    trials = json.load(file)

earlier = [
    row["first_pip_after_connect_ms"] / 1000
    for row in trials["confirm"] + trials["qualify"]
    if row["format"] == "wav24" and row["warmup"] == "standard" and row["trim_ms"] == 350
]
released = next(
    row for row in trials["archive"]
    if row["format"] == "wav24" and row["quiet_gap_s"] == 0
)
first_sound = [median(earlier), released["first_pip_after_connect_ms"] / 1000]

plt.rcParams.update({"font.family": "DejaVu Sans", "text.color": white})
figure = plt.figure(figsize=(12, 4), facecolor=background)
figure.text(.065, .84, "PLAYBACK DELAY", fontsize=13, weight="bold", color=coral)
figure.text(.065, .49, f'{released["median_ms"]:.1f} ms', fontsize=40, weight="bold")
figure.text(.066, .34, "Median from capture to microphone", fontsize=13, color=muted)
figure.text(
    .066, .23,
    f'{released["pulse_quality"]["continuous"]}/{released["expected"]} tones passed continuity',
    fontsize=13, color=muted,
)

figure.text(.49, .84, "TIME TO FIRST SOUND", fontsize=13, weight="bold", color=coral)
figure.text(.49, .74, "After room discovery", fontsize=13, color=muted)
axis = figure.add_axes([.49, .21, .43, .43], facecolor=background)
axis.barh([1, 0], first_sound, height=.28, color=[lilac, coral])
axis.set(xlim=(0, 4.35), ylim=(-.45, 1.65))
axis.set_axis_off()
for y, label, value in zip([1, 0], ["Earlier startup", "Roomwave 0.4.1"], first_sound):
    axis.text(0, y + .24, label, fontsize=11, color=muted)
    axis.text(value + .10, y, f"{value:.2f} s", va="center", fontsize=11, weight="bold")

figure.text(.066, .07, "48 kHz stereo WAV24  ·  Mac Studio and one Sonos One stereo pair",
            fontsize=10, color=muted)
figure.savefig(OUTPUT / "roomwave-benchmarks.png", dpi=120, facecolor=background,
               metadata={"Software": "Matplotlib"})
