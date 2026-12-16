from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path
from typing import Iterable, Mapping


SESSION_CSV_FIELDS = (
    "time",
    "elapsed_s",
    "P",
    "A",
    "BED",
    "SS",
    "BV",
    "BR",
    "HR",
    "HR_age_s",
    "MI",
    "motion_score",
    "TE",
    "TC",
    "STC",
    "MT",
    "MB",
    "McT",
    "McB",
    "Act",
    "BVR",
    "RVR",
    "alerts",
    "frame_elapsed_s",
)

SESSION_REPORT_FIELDS = (
    ("timing_notice", "计时说明"),
    ("source_log", "\u539f\u59cb\u65e5\u5fd7"),
    ("session_csv", "\u4f1a\u8bddCSV"),
    ("bed_enter_at", "\u5165\u5e8a\u65f6\u95f4"),
    ("estimated_sleep_onset_at", "\u4f30\u8ba1\u5165\u7761\u65f6\u95f4"),
    ("sleep_confirmed_at", "\u7761\u7720\u786e\u8ba4\u65f6\u95f4"),
    ("last_wake_at", "\u6700\u540e\u9192\u6765\u65f6\u95f4"),
    ("bed_exit_at", "\u79bb\u5e8a\u65f6\u95f4"),
    ("in_bed_duration", "\u5728\u5e8a\u65f6\u957f"),
    ("active_duration", "\u6d3b\u52a8\u65f6\u957f"),
    ("quiet_duration", "\u5b89\u9759\u65f6\u957f"),
    ("likely_sleep_duration", "\u7591\u4f3c\u7761\u7720\u65f6\u957f"),
    ("sleep_quality_score", "\u7761\u7720\u8d28\u91cf\u8bc4\u5206"),
    ("sleep_quality_components", "\u8bc4\u5206\u5206\u9879"),
    ("sleep_quality_confidence", "\u8bc4\u5206\u6570\u636e\u53ef\u4fe1\u5ea6"),
    ("sleep_quality_note", "\u8bc4\u5206\u8bf4\u660e"),
    ("sleep_segments", "\u7761\u7720\u6bb5\u6570"),
    ("sleep_interruptions", "\u7761\u7720\u4e2d\u65ad\u6b21\u6570"),
    ("turns", "\u7761\u7720\u4e2d\u7ffb\u8eab"),
    ("breath_valid_ratio", "\u547c\u5438\u4fe1\u53f7\u6709\u6548\u7387"),
    ("breath_output_ratio", "\u547c\u5438\u7387\u8f93\u51fa\u8986\u76d6\u7387"),
    ("breath_summary", "\u547c\u5438\u7387\u7edf\u8ba1"),
    ("heart_coverage", "\u5fc3\u7387\u8f93\u51fa\u8986\u76d6\u7387"),
    ("heart_summary", "\u5fc3\u7387\u7edf\u8ba1"),
    ("stream_integrity", "\u6570\u636e\u5b8c\u6574\u6027"),
    ("session_notice", "\u4f1a\u8bdd\u8bf4\u660e"),
)


def render_session_csv(records: Iterable[Mapping[str, object]]) -> str:
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=SESSION_CSV_FIELDS)
    writer.writeheader()
    for record in records:
        writer.writerow({field: record.get(field, "") for field in SESSION_CSV_FIELDS})
    return output.getvalue()


def write_session_csv(
    path: Path, records: Iterable[Mapping[str, object]]
) -> Path:
    rows = list(records)
    if not rows:
        raise ValueError("没有可导出的会话数据")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_session_csv(rows), encoding="utf-8-sig", newline="")
    return path


def render_session_report(values: Mapping[str, object]) -> str:
    generated_at = str(values.get("generated_at") or "--")
    lines = [
        "MRS6130 睡眠雷达测试报告（单次在床会话）",
        f"\u751f\u6210\u65f6\u95f4\uff1a{generated_at}",
        "报告范围：由算法判定入床到离床的一段记录，不是整晚汇总。",
        "",
    ]
    groups = (
        ("一、起止与状态", ("bed_enter_at", "bed_exit_at", "in_bed_duration", "active_duration",
                         "quiet_duration", "likely_sleep_duration", "estimated_sleep_onset_at",
                         "sleep_confirmed_at", "last_wake_at")),
        ("二、评分与适用范围", ("sleep_quality_score", "sleep_quality_components",
                             "sleep_quality_confidence", "sleep_quality_note", "session_notice")),
        ("三、状态事件", ("sleep_segments", "sleep_interruptions", "turns")),
        ("四、呼吸与候选心率", ("breath_valid_ratio", "breath_output_ratio", "breath_summary",
                             "heart_coverage", "heart_summary")),
        ("五、数据质量与文件", ("timing_notice", "stream_integrity", "source_log", "session_csv")),
    )
    labels = dict(SESSION_REPORT_FIELDS)
    unset_times = {"estimated_sleep_onset_at", "sleep_confirmed_at", "last_wake_at"}
    for heading, keys in groups:
        lines.append(heading)
        for key in keys:
            value = values.get(key, "--")
            if key in unset_times and value in (None, "", "--"):
                value = "未检出（未满足算法条件或数据不足）"
            lines.append(f"{labels[key]}：{value}")
        lines.append("")
    lines.extend([
        "阅读说明",
        "• 在床、安静和疑似睡眠是不同状态，不能把安静时长直接当作睡眠时长。",
        "• 未评分不等于0分。4小时是当前软件工程评分的出分门槛，不是健康判定标准。",
        "• 评分数据可信度由信号有效率、输出覆盖与断流等工程规则计算，不是识别准确率。",
        "• 呼吸有效标志与呼吸率输出覆盖是不同指标；候选心率低覆盖时不补零。",
        "• 无超过10秒断流仅说明本记录未触发该断流规则，不保证每帧无丢失或识别完全正确。",
        "• 完整监测时间线及多段在床汇总，请查看上位机“监测报告”生成的HTML。",
    ])
    return "\n".join(lines) + "\n"


def write_session_report(path: Path, values: Mapping[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_session_report(values), encoding="utf-8-sig", newline="")
    return path
