"""逐秒心率与力量逐组 FIT 明细补齐服务（幂等补空、失败隔离、账本与分级告警）。"""

from __future__ import annotations

import datetime as dt
import io
import json
import logging
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import Settings
from app.domain.dates import local_today
from app.parsers.fit import ParsedFit, parse_fit, write_jsonl_gz
from app.storage.activity_source import ActivityRef, load_activities

logger = logging.getLogger("hs.fit_backfill")
ENTITY_REF = "fitBackfill"
PERSISTENT_GAP_DAYS = 3
LEDGER_DIR = "_backfill_reports"
_AUTH_KEYS = (
    "401", "403", "unauthorized", "forbidden", "登录", "认证",
    "重新授权", "token expired", "credential",
)


def write_parsed_fit(garmin_root: Path, parsed: ParsedFit) -> int:
    """将解析结果写入 fit_jsonl/<aid>.jsonl.gz；已存在返回 0（幂等不覆盖）。"""
    out = Path(garmin_root) / "fit_jsonl" / f"{parsed.activity_id}.jsonl.gz"
    return 0 if out.exists() else write_jsonl_gz(parsed, out)


def ensure_fit_jsonl(
    garmin_root: Path,
    aid: str,
    *,
    fetcher: Callable[[str], bytes | None] | None = None,
    parse: Callable[[Path], ParsedFit] | None = None,
) -> bool:
    """保证 fit_jsonl/<aid>.jsonl.gz 就绪；单条失败返回 False，不阻断调用方。"""
    root = Path(garmin_root)
    out = root / "fit_jsonl" / f"{aid}.jsonl.gz"
    if out.exists():
        return True
    fit_path = root / "fit" / f"{aid}.fit"
    try:
        if not fit_path.exists():
            if fetcher is None or not (blob := fetcher(aid)):
                return False
            fit_path.parent.mkdir(parents=True, exist_ok=True)
            fit_path.write_bytes(blob)
        write_jsonl_gz((parse or parse_fit)(fit_path), out)
        return out.exists()
    except Exception as e:  # noqa: BLE001
        logger.warning("就地补齐 %s 明细失败：%s", aid, e)
        return False


@dataclass(slots=True)
class BackfillResult:
    ok: list[str] = field(default_factory=list)
    no_fit: list[str] = field(default_factory=list)
    parse_failed: list[str] = field(default_factory=list)
    skipped: int = 0
    failures: dict[str, str] = field(default_factory=dict)

    @property
    def attempted(self) -> int:
        return len(self.ok) + len(self.no_fit) + len(self.parse_failed)


def missing_fit_ids(garmin_root: Path, refs: Mapping[str, ActivityRef]) -> list[str]:
    d = Path(garmin_root) / "fit_jsonl"
    return sorted(aid for aid in refs if not (d / f"{aid}.jsonl.gz").exists())


def backfill_missing(
    garmin_root: Path,
    refs: Mapping[str, ActivityRef],
    fetcher: Callable[[str], bytes | None],
    *,
    parse: Callable[[Path], ParsedFit] | None = None,
) -> BackfillResult:
    """补齐缺失 FIT 明细（取 .fit → 解析 → 写 gz），逐条隔离异常。"""
    root, parser = Path(garmin_root), parse or parse_fit
    missing = missing_fit_ids(root, refs)
    result, fit_dir = BackfillResult(skipped=len(refs) - len(missing)), root / "fit"

    for aid in missing:
        try:
            blob = fetcher(aid)
        except Exception as e:  # noqa: BLE001
            logger.warning("取 FIT 失败 %s: %s", aid, e)
            result.no_fit.append(aid)
            result.failures[aid] = f"取 FIT 异常 {type(e).__name__}: {e}"
            continue
        if not blob:
            result.no_fit.append(aid)
            result.failures[aid] = "Garmin 未返回 FIT（下载失败或该活动无 FIT）"
            continue
        fit_path = fit_dir / f"{aid}.fit"
        try:
            if not fit_path.exists():
                fit_path.parent.mkdir(parents=True, exist_ok=True)
                fit_path.write_bytes(blob)
            write_parsed_fit(root, parser(fit_path))
        except Exception as e:  # noqa: BLE001
            logger.warning("解析/写入 FIT 失败 %s: %s", aid, e)
            result.parse_failed.append(aid)
            result.failures[aid] = f"解析/写入失败 {type(e).__name__}: {e}"
            continue
        result.ok.append(aid)
    return result


def write_ledger(garmin_root: Path, summary: dict, today: dt.date) -> Path:
    d = Path(garmin_root) / LEDGER_DIR
    d.mkdir(parents=True, exist_ok=True)
    out = d / f"{today.isoformat()}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def _has_gap(summary: dict) -> bool:
    return bool(summary.get("no_fit") or summary.get("parse_failed") or summary.get("failures"))


def build_alert(summary: dict, today: dt.date) -> dict | None:
    no_fit, parse_failed = summary.get("no_fit") or [], summary.get("parse_failed") or []
    failures = summary.get("failures") or {}
    if not (no_fit or parse_failed or failures):
        return None
    reasons = [
        r for cond, r in (
            (no_fit, f"缺 FIT {len(no_fit)} 条"),
            (parse_failed, f"解析失败 {len(parse_failed)} 条"),
            (failures, f"失败明细 {len(failures)} 条（见 {LEDGER_DIR}/）"),
        ) if cond
    ]
    return {
        "title": "逐秒心率明细补齐异常",
        "body": "；".join(reasons) + "。请查看运维台与容器日志。",
        "ref_type": ENTITY_REF, "ref_id": f"{ENTITY_REF}:{today.isoformat()}",
        "link": "/ops", "importance": "high",
    }


def dingtalk_reasons(summary: dict, ledger_dir: Path, today: dt.date) -> list[str]:
    reasons: list[str] = []
    filled, no_fit = summary.get("filled") or [], summary.get("no_fit") or []
    parse_failed, failures = summary.get("parse_failed") or [], summary.get("failures") or {}
    if len(filled) + len(no_fit) + len(parse_failed) > 0 and not filled:
        reasons.append("整批补齐失败")
    if any(k in str(v).lower() for v in failures.values() for k in _AUTH_KEYS):
        reasons.append("Garmin 登录失效，请重新授权")

    consecutive = 0
    for i in range(PERSISTENT_GAP_DAYS):
        p = Path(ledger_dir) / f"{(today - dt.timedelta(days=i)).isoformat()}.json"
        if not p.exists():
            break
        try:
            day_summary = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            break
        if not _has_gap(day_summary):
            break
        consecutive += 1
    if consecutive >= PERSISTENT_GAP_DAYS:
        reasons.append(f"连续 {PERSISTENT_GAP_DAYS} 天仍存在逐秒心率缺口")
    return reasons


def _send_message_center(alert: dict) -> None:
    try:
        from app.db.session import session_scope
        from app.schemas.enums import MessageCategory, MessageImportance
        from app.services.notify_service import send_message_once

        with session_scope() as session:
            send_message_once(
                session, category=MessageCategory.NEED_ACTION,
                title=alert["title"], body=alert["body"],
                ref_type=alert["ref_type"], ref_id=alert["ref_id"], link=alert["link"],
                importance=MessageImportance(alert.get("importance", "normal")),
            )
    except Exception as e:  # noqa: BLE001
        logger.warning("写消息中心告警失败：%s", e)


def _send_dingtalk(settings: Settings, reasons: list[str]) -> None:
    try:
        from app.adapters.dingtalk import DingTalkClient

        client = DingTalkClient(settings)
        if client.enabled:
            text = "\n".join(f"- {r}" for r in reasons)
            client.send_markdown("逐秒心率补齐告警", f"### 逐秒心率补齐告警\n{text}")
    except Exception as e:  # noqa: BLE001
        logger.warning("推钉钉告警失败：%s", e)


def _default_fit_fetcher(garmin: Any) -> Callable[[str], bytes | None]:
    def _fetch(aid: str) -> bytes | None:
        try:
            client = garmin.client()
            blob = client.download_activity(aid, client.ActivityDownloadFormat.ORIGINAL)
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                names = [n for n in z.namelist() if n.lower().endswith(".fit")]
                if len(names) != 1:
                    logger.warning("%s ZIP 内 .fit 数=%d，跳过", aid, len(names))
                    return None
                fit = z.read(names[0])
            if len(fit) < 14 or fit[8:12] != b".FIT":
                logger.warning("%s FIT 头不合法，跳过", aid)
                return None
            return fit
        except Exception as e:  # noqa: BLE001
            if any(k in str(e).lower() for k in _AUTH_KEYS):
                logger.warning("下载 FIT %s 鉴权失效：%s", aid, e)
                raise
            logger.warning("下载 FIT %s 失败：%s", aid, e)
            return None

    return _fetch


def run_backfill(
    settings: Settings,
    *,
    fetcher: Callable[[str], bytes | None] | None = None,
    today: dt.date | None = None,
) -> dict:
    """编排入口：补齐 → 写账本 → 消息中心 → 钉钉。"""
    if fetcher is None:
        from app.adapters.garmin import GarminAdapter

        fetcher = _default_fit_fetcher(GarminAdapter(settings))
    day, garmin_root = today or local_today(settings), Path(settings.raw_data_dir) / "garmin"
    result = backfill_missing(garmin_root, load_activities(garmin_root), fetcher)
    summary = {
        "ok": not result.failures, "filled": result.ok, "no_fit": result.no_fit,
        "parse_failed": result.parse_failed, "skipped": result.skipped, "failures": result.failures,
    }
    ledger = write_ledger(garmin_root, summary, day)
    if (alert := build_alert(summary, day)) is not None:
        _send_message_center(alert)
    if reasons := dingtalk_reasons(summary, ledger.parent, day):
        _send_dingtalk(settings, reasons)
    return summary


__all__ = [
    "BackfillResult", "ENTITY_REF", "LEDGER_DIR", "PERSISTENT_GAP_DAYS",
    "backfill_missing", "build_alert", "dingtalk_reasons", "ensure_fit_jsonl",
    "missing_fit_ids", "run_backfill", "write_ledger", "write_parsed_fit",
]


def main() -> None:
    """CLI 入口：python -m app.services.fit_backfill。"""
    from app.config import get_settings

    print(json.dumps(run_backfill(get_settings()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
