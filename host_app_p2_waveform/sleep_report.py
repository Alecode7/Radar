"""Local monitoring reports from durable CSV, never from summed firmware counters.

Intervals follow the recorder's capped previous-sample convention. Unknown
intervals and monitor edges remain unknown; the final sample adds no dwell.
Only standard-library modules are needed; rendering performs no device access.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
import io
import json
import math
from pathlib import Path

try:
    from .session_metrics import SleepOnsetTracker
except ImportError:
    from session_metrics import SleepOnsetTracker

LOCAL_TZ = timezone(timedelta(hours=8))
STATE_LABELS = {"out": "未判在床", "active": "在床·活动态", "quiet": "在床·安静",
                "sleep": "疑似睡眠", "bed_unknown": "在床·状态未明", "unknown": "未观测"}
STATE_COLORS = {"out": "#c4cfdd", "active": "#e9a23b", "quiet": "#38a89b",
                "sleep": "#5367cb", "bed_unknown": "#b394c7", "unknown": "#e8edf3"}


def duration(seconds: float) -> str:
    value = max(0, round(seconds))
    hours, value = divmod(value, 3600)
    minutes, seconds = divmod(value, 60)
    return (f"{hours}小时{minutes:02d}分" if hours else
            f"{minutes}分{seconds:02d}秒" if minutes else f"{seconds}秒")


def clock(stamp: float | None, *, full: bool = False) -> str:
    if stamp is None:
        return "未检出"
    return datetime.fromtimestamp(stamp, LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S" if full else "%H:%M:%S")


def _finite(value) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("nonfinite number")
    return result


def _stamp(value) -> float:
    result = _finite(value)
    datetime.fromtimestamp(result, LOCAL_TZ)
    return result


def _boolean(value) -> bool:
    text = str(value).lower()
    if text not in ("true", "false", "1", "0"):
        raise ValueError("invalid boolean")
    return text in ("true", "1")


@dataclass(frozen=True)
class _Sample:
    stamp: float
    bed: bool
    active: bool
    state: int
    bv: bool
    br: int
    hr: float | None
    turn: bool
    break_before: bool = False

    @property
    def kind(self) -> str:
        if not self.bed:
            return "out"
        return {1: "active", 2: "quiet", 3: "sleep"}.get(self.state, "bed_unknown")


def _vital(values):
    return {"count": len(values), "mean": sum(values) / len(values) if values else None,
            "min": min(values) if values else None, "max": max(values) if values else None}


def analyze_monitoring_csv(path: Path, *, live: bool = False, snapshot_at: float | None = None) -> dict:
    path = Path(path)
    issues = []
    try:
        document = json.loads(path.with_suffix(".json").read_text(encoding="utf-8-sig"))
        if not isinstance(document, dict):
            raise ValueError("metadata object required")
    except (OSError, ValueError):
        document = {}
        issues.append("缺少或无法读取监测元数据；使用保守的1秒间隔归属上限。")
    try:
        cap = min(5.0, _finite(document.get("dwell_cap_s", 1.0)))
        if cap <= 0:
            raise ValueError("invalid cap")
    except (TypeError, ValueError):
        cap = 1.0
        issues.append("采样间隔元数据无效，使用1秒归属上限。")
    # Read only the prefix present at invocation; later appends belong to a
    # later preview. A malformed trailing row is rejected, never filled in.
    with path.open("rb") as stream:
        payload = stream.read(path.stat().st_size)
    samples, events = [], []
    skipped = 0
    pending_break = False
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig", errors="replace"), newline=""))
    required = {"row_type", "timestamp", "in_bed", "is_active", "sleep_state", "breath_valid", "breath_rate"}
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("请选择mrs6130_night开头的整次监测CSV；该文件缺少必要字段。")
    for row in reader:
        try:
            if row.get("row_type") == "event":
                events.append({"stamp": _stamp(row["timestamp"]), "label": str(row.get("event", ""))})
                continue
            if row.get("row_type") != "status":
                continue
            if any(value is None for value in row.values()):
                raise ValueError("partial CSV row")
            stamp = _stamp(row["timestamp"])
            if samples and stamp < samples[-1].stamp:
                raise ValueError("backward timestamp")
            bed = _boolean(row["in_bed"])
            active = _boolean(row["is_active"])
            bv = _boolean(row["breath_valid"])
            state = int(row["sleep_state"])
            br = int(row["breath_rate"])
            if state not in range(4) or br < 0:
                raise ValueError("invalid status")
            hr = None
            try:
                estimate = _finite(row.get("heart_rate", "0"))
                age = _finite(row.get("heart_age_s", ""))
                if bed and _boolean(row.get("hr_valid", "false")) and estimate > 0 and 0 <= age <= 10:
                    hr = estimate
            except (TypeError, ValueError):
                pass
            samples.append(_Sample(stamp, bed, active, state, bv, br, hr,
                                   _boolean(row.get("turn_event", "false")), pending_break))
            pending_break = False
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            skipped += 1
            pending_break = True
    first = samples[0].stamp if samples else None
    last = samples[-1].stamp if samples else None

    def boundary(key, fallback):
        try:
            return _stamp(document[key])
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return fallback

    start = boundary("started_at", first)
    finish = boundary("finished_at", None)
    end = finish if finish is not None else last
    if live and snapshot_at is not None:
        end = max(end or snapshot_at, _finite(snapshot_at))
    if first is not None and (start is None or start > first):
        start = first
        issues.append("监测启动时间与样本不符，显示范围已回退到首样本。")
    if last is not None and (end is None or end < last):
        end = last
        issues.append("监测结束时间与样本不符，显示范围已延长至最后样本。")
    if start is None:
        start = end
    if end is None:
        end = start
    if start is not None and end is not None and end < start:
        raise ValueError("监测起止时间无效")
    span = max(0.0, end - start) if start is not None and end is not None else 0.0
    segments = []

    def add_interval(a, b, kind):
        if b <= a:
            return
        if segments and segments[-1]["kind"] == kind and abs(segments[-1]["end"] - a) < 0.000001:
            segments[-1]["end"] = b
        else:
            segments.append({"start": a, "end": b, "kind": kind})

    if first is None:
        if start is not None and end is not None:
            add_interval(start, end, "unknown")
    elif start < first:
        add_interval(start, first, "unknown")
    state_seconds = {key: 0.0 for key in STATE_LABELS}
    sessions, current, tracker = [], None, None
    br_values, hr_values = [], []
    br_groups, hr_groups = [], []
    br_group, hr_group = [], []
    valid_br_stamps = valid_hr_stamps = None
    gap_count = 0
    active_seconds = 0.0
    for i, sample in enumerate(samples):
        next_sample = samples[i + 1] if i + 1 < len(samples) else None
        delta = next_sample.stamp - sample.stamp if next_sample else 0.0
        broken = bool(next_sample and next_sample.break_before)
        dwell = min(delta, cap) if not broken else 0.0
        state_seconds[sample.kind] += dwell
        active_seconds += dwell * sample.bed * sample.active
        add_interval(sample.stamp, sample.stamp + dwell, sample.kind)
        if next_sample and delta > dwell:
            add_interval(sample.stamp + dwell, next_sample.stamp, "unknown")
        gap_count += int(delta > 10)
        if sample.bed and current is None:
            current = {"start": sample.stamp, "end": sample.stamp, "observed_s": 0.0,
                       "quiet_s": 0.0, "sleep_s": 0.0, "active_s": 0.0,
                       "samples": 0, "bv_samples": 0, "br": [], "hr": [],
                       "onset": None, "confirmed": None,
                       "start_note": "算法入床" if i and not samples[i - 1].bed and not sample.break_before
                                     and sample.stamp - samples[i - 1].stamp <= cap else "记录起点或中断后，入床边界未确认"}
            tracker = SleepOnsetTracker()
        good_br = sample.bed and sample.bv and sample.br > 0
        good_hr = sample.hr is not None
        for good, value, groups, group, previous, target in (
            (good_br, sample.br, br_groups, br_group, valid_br_stamps, br_values),
            (good_hr, sample.hr, hr_groups, hr_group, valid_hr_stamps, hr_values),
        ):
            if not good:
                if group:
                    groups.append(group[:])
                    group.clear()
            else:
                if group and (sample.break_before or previous is None or sample.stamp - previous > cap):
                    groups.append(group[:])
                    group.clear()
                group.append((sample.stamp, value))
                target.append(value)
        valid_br_stamps = sample.stamp if good_br else None
        valid_hr_stamps = sample.stamp if good_hr else None
        if current is not None and sample.bed:
            current["samples"] += 1
            current["bv_samples"] += int(sample.bv)
            current["observed_s"] += dwell
            current["quiet_s"] += dwell * (sample.kind == "quiet")
            current["sleep_s"] += dwell * (sample.kind == "sleep")
            current["active_s"] += dwell * sample.active
            current["end"] = sample.stamp + dwell
            if good_br:
                current["br"].append(sample.br)
            if good_hr:
                current["hr"].append(sample.hr)
            tracker.update(sample.stamp, sample.bed, sample.state)
            current["onset"] = tracker.estimated_onset_at
            current["confirmed"] = tracker.confirmed_at
            if next_sample is None or not next_sample.bed or delta > cap or broken:
                current["end_note"] = ("记录结束时仍在床" if next_sample is None else
                                       "数据中断，离床边界未确认" if delta > cap or broken else "算法离床")
                current["breath"] = _vital(current.pop("br"))
                current["heart"] = _vital(current.pop("hr"))
                sessions.append(current)
                current = tracker = None
    if br_group:
        br_groups.append(br_group)
    if hr_group:
        hr_groups.append(hr_group)
    if last is not None and end > last:
        add_interval(last, end, "unknown")
    state_seconds["unknown"] = sum(s["end"] - s["start"] for s in segments if s["kind"] == "unknown")
    bed_seconds = sum(state_seconds[k] for k in ("active", "quiet", "sleep", "bed_unknown"))
    observed = sum(value for key, value in state_seconds.items() if key != "unknown")
    if skipped:
        issues.append(f"跳过{skipped}条不完整、无效或时间倒退的记录；相关区间不补成有效状态。")
    if document.get("write_error"):
        issues.append("原记录器报告写入故障：" + str(document["write_error"]))
    edge_unknown = ((first - start) + (end - last)) if first is not None else span
    internal_unknown = max(0.0, state_seconds["unknown"] - edge_unknown)
    if not samples:
        issues.append("没有有效状态样本，不能推断在床或睡眠。")
    elif len(samples) == 1:
        issues.append("只有1条状态样本，无法形成连续观察时长。")
    if finish is None and not live:
        issues.append("缺少正常结束标记；仅报告已有样本范围。")
    if internal_unknown > 0.000001:
        issues.append(f"样本之间存在{duration(internal_unknown)}未观测区间，未推断为睡眠或离床。")
    bed_samples = sum(s.bed for s in samples)
    for session in sessions:
        session["breath_coverage"] = 100 * session["breath"]["count"] / session["samples"] if session["samples"] else 0
        session["heart_coverage"] = 100 * session["heart"]["count"] / session["samples"] if session["samples"] else 0
    return {"source": str(path), "metadata": document.get("metadata", {}), "live": live,
            "generated_at": clock(datetime.now(LOCAL_TZ).timestamp(), full=True),
            "started_at": start, "ended_at": end, "first": first, "last": last,
            "span_s": span, "observed_s": observed, "unknown_s": state_seconds["unknown"],
            "edge_unknown_s": edge_unknown, "internal_unknown_s": internal_unknown,
            "bed_s": bed_seconds, "active_s": active_seconds, "state_seconds": state_seconds,
            "samples": len(samples), "bed_samples": bed_samples, "skipped": skipped,
            "gap_count": gap_count, "dwell_cap_s": cap, "sessions": sessions,
            "breath": _vital(br_values), "heart": _vital(hr_values),
            "breath_coverage": 100 * len(br_values) / bed_samples if bed_samples else 0,
            "heart_coverage": 100 * len(hr_values) / bed_samples if bed_samples else 0,
            "breath_valid_ratio": 100 * sum(s.bed and s.bv for s in samples) / bed_samples if bed_samples else 0,
            "turn_flag_samples": sum(s.turn for s in samples),
            "segments": segments, "events": events, "issues": issues,
            "br_series": br_groups, "hr_series": hr_groups}


def _e(value) -> str:
    return escape(str(value), quote=True)


def _vital_text(stats: dict) -> str:
    if not stats["count"]:
        return "无有效输出"
    return f"均值{stats['mean']:.1f}，范围{stats['min']:g}—{stats['max']:g} 次/分"


def _timeline(report: dict) -> str:
    start = report["started_at"]
    span = report["span_s"]
    if not span or start is None:
        return '<p class="empty">样本不足，暂不绘制时间线。</p>'
    parts = ['<svg viewBox="0 0 1000 92" role="img" aria-label="算法状态时间线">']
    for segment in report["segments"]:
        x = 30 + 940 * (segment["start"] - start) / span
        width = 940 * (segment["end"] - segment["start"]) / span
        title = f"{STATE_LABELS[segment['kind']]} · {clock(segment['start'], full=True)} 至 {clock(segment['end'], full=True)}"
        parts.append(f'<rect x="{x:.3f}" y="12" width="{width:.3f}" height="35" fill="{STATE_COLORS[segment["kind"]]}"><title>{_e(title)}</title></rect>')
    for fraction in (0, .25, .5, .75, 1):
        x = 30 + fraction * 940
        anchor = "start" if fraction == 0 else "end" if fraction == 1 else "middle"
        parts.append(f'<text x="{x:g}" y="74" text-anchor="{anchor}">{clock(start + span * fraction)}</text>')
    parts.append('</svg><div class="legend">')
    parts.extend(f'<span><i style="background:{STATE_COLORS[key]}"></i>{_e(label)} · {duration(report["state_seconds"][key])}</span>'
                 for key, label in STATE_LABELS.items())
    return ''.join(parts) + '</div>'


def _chart(report: dict, key: str, color: str, title: str) -> str:
    groups = report[key]
    values = [value for group in groups for _, value in group]
    if not values:
        return '<div class="empty">没有符合条件的有效输出；不以0代替。</div>'
    # Use the common valid-output window for both vital charts, so a short
    # bedside test is not squeezed into a few pixels by hours of empty room.
    all_times = [stamp for name in ('br_series', 'hr_series') for group in report[name] for stamp, _ in group]
    start = min(all_times)
    chart_end = max(all_times)
    span = max(chart_end - start, 1)
    low, high = min(values), max(values)
    pad = max((high - low) * .15, 1)
    low = max(0, low - pad)
    high += pad
    parts = [f'<svg viewBox="0 0 1000 200" role="img" aria-label="{_e(title)}趋势">']
    for fraction in (0, .5, 1):
        y = 24 + 134 * fraction
        value = high - (high - low) * fraction
        parts.append(f'<path d="M48 {y:g} H970" class="gridline"/><text x="36" y="{y+4:g}" text-anchor="end">{value:.0f}</text>')
    step = max(1, math.ceil(len(values) / 900))
    offset = 0
    for group in groups:
        points = [(stamp, value) for i, (stamp, value) in enumerate(group, offset) if i % step == 0]
        offset += len(group)
        xy = [(48 + 922 * (stamp - start) / span, 24 + 134 * (high - value) / (high - low)) for stamp, value in points]
        if len(xy) > 1:
            coords = ' '.join(f'{x:.2f},{y:.2f}' for x, y in xy)
            parts.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2"/>')
        for (stamp, value), (x, y) in zip(points, xy):
            parts.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.4" fill="{color}"><title>{clock(stamp, full=True)} · {value:g} 次/分</title></circle>')
    parts.append(f'<text x="48" y="190">{clock(start)}</text><text x="970" y="190" text-anchor="end">{clock(chart_end)}</text></svg>')
    parts.append('<p class="caption">两图横轴均为有效输出覆盖的时段，完整监测范围见状态时间线。缺测处断开；图表最多约900点，统计使用全部有效样本。</p>')
    return ''.join(parts)


def render_monitoring_html(report: dict) -> str:
    short = report["bed_s"] < 4 * 3600
    kind = "进行中快照" if report["live"] else "短时测试" if short else "整次监测"
    title = "睡眠雷达监测报告"
    issues = report["issues"]
    coverage = 100 * report["observed_s"] / report["span_s"] if report["span_s"] else 0
    cards = [
        ("监测范围", duration(report["span_s"]), "从本次开始到结束；不等于睡眠时长"),
        ("算法在床", duration(report["bed_s"]), f"{len(report['sessions'])}段在床记录，未知区间不累计"),
        ("无明显活动", duration(max(0, report["bed_s"] - report["active_s"])), "在床且活动标志A=0；不等于睡眠"),
        ("疑似睡眠", duration(report["state_seconds"]["sleep"]), "仅累计固件SS=3对应的可观测区间"),
        ("可归属采样覆盖", f"{coverage:.1f}%", f"{duration(report['unknown_s'])}未观测 · {report['samples']}条有效状态"),
    ]
    if not report["samples"]:
        summary = "尚无有效状态数据，暂不能分析在床和睡眠。"
    elif not report["bed_samples"]:
        summary = "本次记录中算法未判定在床；如实际有人在床，需要结合现场标记排查漏检。"
    elif not report["state_seconds"]["sleep"]:
        summary = f"本次识别到{len(report['sessions'])}段在床记录，未出现可累计的疑似睡眠状态；这不代表实际没有睡眠。"
    else:
        summary = f"本次累计在床{duration(report['bed_s'])}，其中疑似睡眠状态{duration(report['state_seconds']['sleep'])}。"
    score_note = ("当前在床观察不足4小时，沿用原软件规则不提供睡眠评分；“未评分”不等于0分。"
                  if short else "整次报告不把分段固件计数或各会话分数直接相加；工程评分仍见单次会话TXT。")
    rows = []
    for index, session in enumerate(report["sessions"], 1):
        note = session["start_note"] + "；" + session["end_note"]
        rows.append('<tr>' + ''.join(f'<td>{_e(value)}</td>' for value in (
            index, clock(session["start"], full=True), clock(session["end"], full=True),
            duration(session["observed_s"]), duration(session["quiet_s"]), duration(session["sleep_s"]),
            _vital_text(session["breath"]), f'{session["breath_coverage"]:.0f}%',
            clock(session["onset"], full=True), clock(session["confirmed"], full=True), note)) + '</tr>')
    if not rows:
        rows.append('<tr><td colspan="11">没有在床记录。</td></tr>')
    event_labels = {"monitoring_started": "开始监测", "monitoring_finished": "结束监测"}
    event_rows = ''.join(f'<tr><td>{clock(e["stamp"], full=True)}</td><td>{_e(event_labels.get(e["label"], e["label"]))}</td></tr>' for e in report["events"][:200])
    if not event_rows:
        event_rows = '<tr><td colspan="2">没有现场标记。</td></tr>'
    metadata = report["metadata"] if isinstance(report["metadata"], dict) else {}
    installation = metadata.get("installation", {})
    install_labels = {"height_above_bed_m": "芯片距床面（米）", "height_m": "离地高度（米）",
                      "bed_height_m": "床面离地（米）", "horizontal_m": "水平距离（米）",
                      "pitch_deg": "向下倾角（度）", "mount": "摆放位置", "bin_size_cm": "距离单元（厘米）"}
    install_text = '；'.join(f'{install_labels.get(key, key)}：{value}' for key, value in installation.items() if value not in (None, "")) if isinstance(installation, dict) else str(installation)
    warnings = ''.join(f'<li>{_e(issue)}</li>' for issue in issues)
    notices = f'<aside class="notice"><strong>数据质量提示</strong><ul>{warnings}</ul></aside>' if issues else '<p class="ok">未发现超过归属上限的采样缺口或记录读取错误。此项不代表人体识别准确率。</p>'
    card_html = ''.join(f'<article class="card"><h2>{_e(label)}</h2><strong>{_e(value)}</strong><p>{_e(note)}</p></article>' for label, value, note in cards)
    details = [
        ("监测文件", report["source"]), ("首个状态样本", clock(report["first"], full=True)),
        ("最后状态样本", clock(report["last"], full=True)), ("固件标识", metadata.get("firmware_marker", "未记录")),
        ("安装信息（填写值）", install_text or "未填写"),
        ("设备安装补偿", "已有设备回传确认" if metadata.get("device_mount_confirmed") else "未取得设备回传确认，不能将填写值视为已生效"),
        ("床区依据", metadata.get("zone_authority", "未记录")),
        ("时间统计规则", f"前一样本最多延续{report['dwell_cap_s']:g}秒；超出与起止边缘均未观测，最后样本不追加时长"),
        ("状态统计规则", "时间线中的活动态SS=1可能包括进入安静前的过渡；安静态为SS=2，疑似睡眠为SS=3。无明显活动按在床且A=0单独统计"),
        ("呼吸统计规则", "仅在床、BV=1且BR>0；覆盖率以在床样本为分母"),
        ("候选心率规则", "仅在床、HR>0、hr_valid=1且数据年龄0—10秒；重复估计仍是重复样本，不是独立心搏计数。覆盖率按在床状态样本计算，与单次TXT按估计尝试计数的口径不同"),
        ("翻身标志样本", f"{report['turn_flag_samples']}条；不等于实际翻身次数，不叠加固件累计计数"),
        ("评分范围", "原软件工程规则用于趋势对比；本报告不生成深睡、浅睡或REM分期"),
    ]
    detail_html = ''.join(f'<dt>{_e(label)}</dt><dd>{_e(value)}</dd>' for label, value in details)
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · {_e(clock(report['started_at'], full=True))}</title>
<style>
:root{{--ink:#16283e;--muted:#52657a;--line:#dce5ef;--paper:#fff;--accent:#3157c7}}
*{{box-sizing:border-box}}body{{margin:0;background:#f2f5fa;color:var(--ink);font:15px/1.65 "Microsoft YaHei UI",sans-serif}}
main{{max-width:1280px;margin:auto;padding:32px 24px}}header{{display:flex;justify-content:space-between;gap:20px;align-items:start;margin-bottom:22px}}
h1{{font-size:30px;letter-spacing:.04em;margin:3px 0}}h2{{font-size:19px;margin:0 0 12px}}p{{margin:8px 0}}.muted,.caption{{color:var(--muted)}}.caption{{font-size:13px}}
.eyebrow{{font-size:12px;letter-spacing:.18em;color:var(--accent);font-weight:bold}}.badge{{padding:5px 12px;border-radius:18px;background:#e7edff;color:#2546ac;display:inline-block}}
nav{{display:flex;gap:16px;flex-wrap:wrap}}a{{color:#2546ac;text-underline-offset:4px}}a:focus-visible{{outline:3px solid #3157c7;outline-offset:4px}}
.cards{{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:20px 0}}.card,section{{background:var(--paper);border:1px solid var(--line);border-radius:14px;padding:20px}}
.card h2{{font-size:13px;color:var(--muted);font-weight:normal}}.card strong{{font-size:25px}}.card p{{font-size:12px;color:var(--muted);line-height:1.55}}section{{margin:16px 0}}.summary{{border-left:4px solid var(--accent)}}
.notice{{background:#fff6e6;border:1px solid #e4bd74;border-radius:12px;padding:16px 20px;margin:16px 0}}.ok{{color:#176154}}.legend{{display:flex;gap:12px;flex-wrap:wrap;font-size:13px}}.legend i{{display:inline-block;width:11px;height:11px;border-radius:3px;margin-right:6px}}
.charts{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}.charts section{{min-width:0;margin:0}}svg{{display:block;width:100%;height:auto}}svg text{{font:12px "Microsoft YaHei UI",sans-serif;fill:#52657a}}.gridline{{stroke:#e5ebf2;stroke-width:1}}.empty{{color:var(--muted);padding:25px 0}}
.table-wrap{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{text-align:left;padding:10px;border-bottom:1px solid var(--line);vertical-align:top}}th{{background:#f6f8fc;white-space:nowrap}}td{{min-width:85px}}dl{{display:grid;grid-template-columns:165px 1fr;gap:10px 18px;font-size:13px}}dt{{color:var(--muted)}}dd{{margin:0;overflow-wrap:anywhere}}footer{{font-size:12px;color:var(--muted);padding:10px 0 24px}}
@media(max-width:950px){{.cards{{grid-template-columns:repeat(2,minmax(0,1fr))}}.charts{{grid-template-columns:1fr}}header{{display:block}}}}
@media(max-width:540px){{main{{padding:18px 12px}}h1{{font-size:24px}}.cards{{grid-template-columns:1fr}}dl{{grid-template-columns:1fr}}}}
@media print{{body{{background:white}}main{{padding:0;max-width:none}}nav{{display:none}}section,.card{{break-inside:avoid;border-color:#aaa}}.cards{{grid-template-columns:repeat(3,1fr)}}.table-wrap{{overflow:visible}}table{{font-size:9px}}td{{min-width:0}}header{{margin-bottom:8px}}}}
</style></head><body><main>
<header><div><div class="eyebrow">MRS6130 · MONITORING REPORT</div><h1>{title}</h1><p class="muted">{_e(clock(report['started_at'], full=True))} — {_e(clock(report['ended_at'], full=True))} · 北京时间</p></div><div><span class="badge">{kind}</span><p class="caption">生成于 {_e(report['generated_at'])}</p></div></header>
<nav aria-label="报告导航"><a href="#overview">结果概览</a><a href="#timeline">状态时间线</a><a href="#vitals">输出趋势</a><a href="#sessions">在床分段</a><a href="#details">统计依据</a></nav>
<div class="cards">{card_html}</div>
<section id="overview" class="summary"><h2>先看这几项</h2><p>{_e(summary)}</p><p>{_e(score_note)}</p><p class="caption">这些是雷达算法状态与采样统计，不将安静自动算作睡眠，也不把“未判在床”直接解释为现场无人。</p></section>
{notices}
<section id="timeline"><h2>状态时间线</h2>{_timeline(report)}<p class="caption">同一条时间轴覆盖全部监测范围；未观测区间不参与在床或睡眠累计。起止边缘共{duration(report['edge_unknown_s'])}未观测。悬停可看时间。</p></section>
<div id="vitals" class="charts"><section><h2>呼吸率输出</h2><p>{_e(_vital_text(report['breath']))}</p><p class="caption">有效{report['breath']['count']}条 · 在床样本覆盖{report['breath_coverage']:.1f}% · BV有效标志{report['breath_valid_ratio']:.1f}%</p>{_chart(report, 'br_series', '#238778', '呼吸率')}</section>
<section><h2>候选心率输出</h2><p>{_e(_vital_text(report['heart']))}</p><p class="caption">新鲜有效{report['heart']['count']}条 · 在床样本覆盖{report['heart_coverage']:.1f}% · 低覆盖不补零</p>{_chart(report, 'hr_series', '#5367cb', '候选心率')}</section></div>
<section id="sessions"><h2>各段在床记录</h2><p class="caption">次数由记录分段得到；断档会拆分并标注未知边界，不代表实际上下床次数。所有时长按可观测区间估算。</p><div class="table-wrap"><table><thead><tr><th>段</th><th>开始</th><th>结束</th><th>在床观察</th><th>安静</th><th>疑似睡眠</th><th>呼吸率</th><th>BR覆盖</th><th>估计入睡</th><th>状态确认</th><th>边界说明</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>
<section><h2>现场标记与监测事件</h2><table><thead><tr><th>时间</th><th>记录</th></tr></thead><tbody>{event_rows}</tbody></table><p class="caption">最多展示前200条事件，完整记录保留在CSV中；人工标记不会修改算法状态。</p></section>
<section id="details"><h2>数据来源与统计依据</h2><dl>{detail_html}</dl></section>
<footer>离线报告，无需联网。可使用浏览器打印或另存为PDF。原始CSV、JSON和TXT继续保留；本报告不修改设备算法或校准参数。</footer>
</main></body></html>'''


def write_monitoring_report(path: Path, *, live: bool = False, snapshot_at: float | None = None,
                            output_path: Path | None = None) -> Path:
    path = Path(path)
    report = analyze_monitoring_csv(path, live=live, snapshot_at=snapshot_at)
    output_path = Path(output_path) if output_path else path.with_name(path.stem + ("_preview.html" if live else "_report.html"))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_monitoring_html(report), encoding="utf-8")
    return output_path
