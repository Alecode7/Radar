from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager


LOG_DIR = Path.home() / "Desktop" / "MRS6130\u7761\u7720\u96f7\u8fbe\u65e5\u5fd7"
OUTPUT = LOG_DIR / "latest_sleep_test_curves.png"


def positive_float(row: dict[str, str], key: str) -> float | None:
    value = float(row.get(key) or 0)
    return value if value > 0 else None


def main() -> None:
    paths = sorted(LOG_DIR.glob("mrs6130_session_*.csv"), key=lambda path: path.stat().st_mtime)
    if not paths:
        raise FileNotFoundError("No MRS6130 session CSV found")

    csv_path = paths[-1]
    with csv_path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError(f"No rows in {csv_path}")

    font_path = Path(r"C:\Windows\Fonts\msyh.ttc")
    if font_path.exists():
        font_manager.fontManager.addfont(str(font_path))
        plt.rcParams["font.family"] = "Microsoft YaHei"
    plt.rcParams["axes.unicode_minus"] = False

    times = [datetime.strptime(row["time"], "%Y-%m-%d %H:%M:%S.%f") for row in rows]
    heart = [positive_float(row, "HR") for row in rows]
    breath = [positive_float(row, "BR") for row in rows]
    sleep_state = [int(row.get("SS") or 0) for row in rows]
    motion = [float(row.get("motion_score") or 0) for row in rows]
    bed = [int(row.get("BED") or 0) for row in rows]
    turn_times = [time for time, row in zip(times, rows) if int(row.get("TE") or 0) == 1]

    valid_heart = [value for value in heart if value is not None]
    valid_breath = [value for value in breath if value is not None]
    heart_mean = sum(valid_heart) / len(valid_heart) if valid_heart else 0.0
    breath_mean = sum(valid_breath) / len(valid_breath) if valid_breath else 0.0

    fig, axes = plt.subplots(4, 1, figsize=(14, 10), sharex=True, constrained_layout=True)
    fig.suptitle(
        "MRS6130 \u957f\u65f6\u95f4\u7761\u7720\u6d4b\u8bd5\u66f2\u7ebf\n" + csv_path.name,
        fontsize=15,
        fontweight="bold",
    )

    ax = axes[0]
    ax.plot(times, heart, color="#2563eb", marker="o", markersize=2.5, linewidth=1.4,
            label="\u5fc3\u7387")
    if heart_mean:
        ax.axhline(heart_mean, color="#1d4ed8", linestyle="--", alpha=0.55,
                   label=f"\u6709\u6548\u5747\u503c {heart_mean:.1f}")
    ax.set_ylabel("\u5fc3\u7387 (\u6b21/\u5206)")
    ax.set_ylim(45, 75)
    ax.grid(True, alpha=0.25)
    ax.legend(loc="upper right")

    ax = axes[1]
    ax.plot(times, breath, color="#ea580c", marker="o", markersize=2.2, linewidth=1.25,
            label="\u547c\u5438\u7387")
    if breath_mean:
        ax.axhline(breath_mean, color="#c2410c", linestyle="--", alpha=0.55,
                   label=f"\u6709\u6548\u5747\u503c {breath_mean:.1f}")
    ax.set_ylabel("\u547c\u5438 (\u6b21/\u5206)")
    ax.set_ylim(8, 26)
    ax.grid(True, alpha=0.25)
    ax.legend(loc="upper right")

    ax = axes[2]
    ax.step(times, sleep_state, where="post", color="#0891b2", linewidth=1.5,
            label="\u7761\u7720\u72b6\u6001")
    ax.fill_between(times, sleep_state, 0, step="post", color="#0891b2", alpha=0.10)
    ax.set_ylabel("\u72b6\u6001")
    ax.set_yticks([0, 1, 2, 3])
    ax.set_yticklabels(["\u79bb\u5e8a", "\u6d3b\u52a8", "\u5b89\u9759", "\u7591\u4f3c\u7761\u7720"])
    ax.set_ylim(-0.2, 3.2)
    ax.grid(True, alpha=0.25)
    ax.legend(loc="upper right")

    ax = axes[3]
    ax.plot(times, motion, color="#7c3aed", linewidth=1.2, label="\u4f53\u52a8\u6307\u6570")
    ax.fill_between(times, motion, 0, color="#7c3aed", alpha=0.10)
    ax.step(times, [value * 100 for value in bed], where="post", color="#16a34a",
            linewidth=1.2, alpha=0.75, label="\u5728\u5e8a")
    for index, turn_time in enumerate(turn_times):
        ax.axvline(turn_time, color="#dc2626", linestyle="--", linewidth=1.2,
                   label="\u7ffb\u8eab\u4e8b\u4ef6" if index == 0 else None)
    ax.set_ylabel("\u4f53\u52a8 / \u5728\u5e8a")
    ax.set_ylim(0, 110)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.grid(True, alpha=0.25)
    ax.legend(loc="upper right")

    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    axes[-1].set_xlabel("\u65f6\u95f4")
    for ax in axes:
        for turn_time in turn_times:
            if ax is not axes[3]:
                ax.axvline(turn_time, color="#dc2626", linestyle=":", linewidth=0.9, alpha=0.45)

    fig.savefig(OUTPUT, dpi=180)
    print(f"CSV={csv_path}")
    print(f"PNG={OUTPUT}")


if __name__ == "__main__":
    main()
