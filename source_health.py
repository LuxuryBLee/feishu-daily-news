"""Per-run counters only. Never include request URLs, headers, or payloads."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import os

_report = ContextVar("digest_source_report", default=None)
_probe = ContextVar("digest_source_probe", default=None)
_FINISH_REASONS = ("stop", "length", "content_filter", "tool_calls",
                   "function_call", "insufficient_system_resource")


def _timestamp(value):
    if not value:
        return None
    try:
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            stamp = parsedate_to_datetime(value)
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


@dataclass
class Probe:
    section: str
    provider: str
    raw: int | None = None
    candidates: int = 0
    eligible: int = 0
    fresh: int = 0
    selected: int = 0
    repeated: int = 0
    latest: datetime | None = None
    issues: set = field(default_factory=set)

    @property
    def status(self):
        if self.issues:
            prefix = "partial: " if self.candidates else ""
            return prefix + ", ".join(sorted(self.issues))
        if self.raw == 0:
            return "valid-empty"
        if not self.candidates:
            return "filtered-at-source"
        return "ok"


class Report:
    def __init__(self):
        self.rows = {}
        self.analyses = {}

    def markdown(self):
        lines = [
            "## 早报数据源诊断",
            "",
            "| 板块 | 来源 | 状态 | 原始 | 来源筛后 | 编辑筛后 | 去重后 | 入选 | 重复兜底 | 最新条目时间（UTC） |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
        for row in self.rows.values():
            latest = row.latest.isoformat(timespec="seconds") if row.latest else "—"
            raw = row.raw if row.raw is not None else "—"
            lines.append(f"| {row.section} | {row.provider} | {row.status} | {raw} | "
                         f"{row.candidates} | {row.eligible} | {row.fresh} | {row.selected} | {row.repeated} | {latest} |")
        lines.extend(["", "valid-empty 表示上游响应成功但没有条目，不等于服务故障。"
                      "时间来自上游条目，不等于抓取时间；无时间时显示 —。"])
        if self.analyses:
            lines.extend(["", "## 中文解读诊断", "", "| 板块 | 结果 | finish_reason |",
                          "| --- | --- | --- |"])
            for section, (status, finish) in self.analyses.items():
                lines.append(f"| {section} | {status} | {finish} |")
            lines.extend(["", "除 generated 与 no-items 外，均已用来源摘要替代中文解读。"])
        return "\n".join(lines) + "\n"

    def publish(self):
        output = os.getenv("GITHUB_STEP_SUMMARY")
        if output and (self.rows or self.analyses):
            try:
                with Path(output).open("a", encoding="utf-8") as file:
                    file.write(self.markdown())
            except OSError:
                print("⚠️ 未能写入数据源诊断；不影响早报流程。")


@contextmanager
def collect(report):
    token = _report.set(report)
    try:
        yield
    finally:
        _report.reset(token)
        report.publish()


def run_source(section, provider, fetch, *args, **kwargs):
    report = _report.get()
    if report is None:
        return fetch(*args, **kwargs)
    row = report.rows[(section, provider)] = Probe(section, provider)
    token = _probe.set(row)
    try:
        items = fetch(*args, **kwargs)
        row.candidates = len(items)
        return [dict(item, _health_provider=provider) for item in items]
    except Exception:
        row.issues.add("source-error")
        raise
    finally:
        _probe.reset(token)


def issue(kind):
    row = _probe.get()
    if row:
        row.issues.add(kind)


def raw_count(n):
    row = _probe.get()
    if row:
        row.raw = n


def publication(value):
    row = _probe.get()
    if row:
        stamp = _timestamp(value)
        if stamp and (row.latest is None or stamp > row.latest):
            row.latest = stamp


def count(section, stage, items):
    report = _report.get()
    if not report:
        return
    for item in items:
        row = report.rows.get((section, item.get("_health_provider")))
        if row:
            setattr(row, stage, getattr(row, stage) + 1)


def analysis(section, status, finish=None):
    """Record only a fixed status and an allowlisted finish reason."""
    report = _report.get()
    if report:
        safe = finish if isinstance(finish, str) and finish in _FINISH_REASONS else "—"
        report.analyses[section] = (status, safe)
