"""只读影子对比 CLI：历史 470 天旧规则（v1.3.0 口径）vs 新版 sse_bridge（v2.3.0 全权接管）。

严禁写库！用于上线前核查优先级迁移矩阵、逐日触发原因差异与高风险日清单。
用法：
  cd backend && .venv/Scripts/python.exe -m app.orchestrator.shadow_diff_cli --limit 470
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import Counter
from typing import Any

from sqlmodel import Session, select

from app.config import Settings, get_settings
from app.db.models import AcwrRow, StandardDailyRow
from app.db.session import engine
from app.domain.baseline import compute_all
from app.domain.risk import RiskInput
from app.domain.risk import evaluate as evaluate_legacy_risk
from app.schemas.domain import AcwrSnapshot, StandardDaily
from app.schemas.enums import PriorityLevel
from app.services.plan_context import training_streak_days
from app.services.reports.lifestyle_context import load_daily_lifestyle
from app.services.sse_bridge import evaluate_day_for_host
from app.storage.derived_store import load_range
from app.storage.standard_store import load_standard_range
from sse.schemas import DataTier

_LEGACY_TO_P = {
    PriorityLevel.REST: "P1",
    PriorityLevel.REDUCE: "P2",
    PriorityLevel.PROGRESS: "P3",
    PriorityLevel.MAINTAIN: "P4",
}


def _row_to_sd(row: StandardDailyRow) -> StandardDaily:
    return StandardDaily(
        date=row.date,
        resting_heart_rate=row.resting_heart_rate,
        hrv_last_night_avg=row.hrv_last_night_avg,
        hrv_status=row.hrv_status,
        hrv_low_upper=row.hrv_low_upper,
        hrv_balanced_high=row.hrv_balanced_high,
        sleep_duration_sec=row.sleep_duration_sec,
        sleep_score=row.sleep_score,
        body_battery_morning=row.body_battery_morning,
        body_battery_wake=row.body_battery_wake,
        weight_kg=row.weight_kg,
    )


def _row_to_acwr(row: AcwrRow | None) -> AcwrSnapshot | None:
    if row is None:
        return None
    return AcwrSnapshot(
        date=row.date,
        ctl_42d=row.ctl_42d,
        atl_7d=row.atl_7d,
        tsb_42d=row.tsb_42d,
        acwr_42d=row.acwr_42d,
        monotony_7d=row.monotony_7d,
        weekly_strain=row.weekly_strain,
        acwr_uncertain=row.acwr_uncertain,
        aerobic_acwr_28d=row.aerobic_acwr_28d,
        aerobic_acwr_zone=row.aerobic_acwr_zone,
        aerobic_monotony_7d=row.aerobic_monotony_7d,
        aerobic_cv_pct=row.aerobic_cv_pct,
        strength_acwr_28d=row.strength_acwr_28d,
        strength_acwr_zone=row.strength_acwr_zone,
        strength_volume_7d_kg=row.strength_volume_7d_kg,
        strength_volume_28d_ewma=row.strength_volume_28d_ewma,
        combined_acwr_28d=row.combined_acwr_28d,
    )


def run_shadow_diff(
    session: Session,
    settings: Settings,
    *,
    limit: int = 470,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> dict[str, Any]:
    """只读执行旧规则 vs sse_bridge 全量逐日回放，返回迁移矩阵与差异清单。"""
    all_dailies = load_standard_range(session, dt.date(1970, 1, 1), dt.date(2100, 1, 1))
    q = select(StandardDailyRow).order_by(StandardDailyRow.date.asc())  # type: ignore[attr-defined]
    if date_from is not None:
        q = q.where(StandardDailyRow.date >= date_from)
    if date_to is not None:
        q = q.where(StandardDailyRow.date <= date_to)
    rows = list(session.exec(q).all())
    if limit > 0 and len(rows) > limit:
        rows = rows[-limit:]

    acwr_map = {
        r.date: _row_to_acwr(r)
        for r in session.exec(select(AcwrRow)).all()
    }

    matrix: Counter[str] = Counter()
    diffs: list[dict[str, Any]] = []
    high_risk_days: list[dict[str, Any]] = []
    tier0_skipped = 0

    for row in rows:
        day = row.date
        sd = _row_to_sd(row)
        baselines = compute_all(all_dailies, day)
        snap = acwr_map.get(day)
        loads_14 = {
            r.date: float(r.combined or 0.0)
            for r in load_range(session, day - dt.timedelta(days=14), day - dt.timedelta(days=1))
        }
        hrv_b, rhr_b = baselines.get("hrv_last_night_avg"), baselines.get("resting_heart_rate")
        try:
            ls = load_daily_lifestyle(session, day, settings, sd=sd)
        except Exception:  # noqa: BLE001
            ls = {}
        r_inp = RiskInput(
            on_date=day,
            acwr_ratio=snap.acwr_42d if snap else None,
            hrv_status=sd.hrv_status,
            hrv_last_night_avg=sd.hrv_last_night_avg,
            hrv_baseline=hrv_b.mean if (hrv_b and hrv_b.mature) else None,
            resting_heart_rate=sd.resting_heart_rate,
            rhr_baseline=rhr_b.mean if (rhr_b and rhr_b.mature) else None,
            sleep_score=sd.sleep_score,
            body_battery_morning=sd.body_battery_morning,
            hrv_low_upper=sd.hrv_low_upper,
            hrv_balanced_high=sd.hrv_balanced_high,
            sleep_hours=round(sd.sleep_duration_sec / 3600.0, 2) if sd.sleep_duration_sec else None,
            tsb=snap.tsb_42d if snap else None,
            monotony_7d=snap.monotony_7d if snap else None,
            training_streak_days=training_streak_days(loads_14, day),
            hrv_baseline_std=hrv_b.std if hrv_b else None,
            hrv_baseline_mature=bool(hrv_b and hrv_b.mature),
            rhr_baseline_mature=bool(rhr_b and rhr_b.mature),
            is_night_shift_today=bool(ls.get("night_shift_today")),
            is_night_shift_yesterday=bool(ls.get("night_shift_prev")),
            alcohol_prev=bool(ls.get("alcohol_prev")),
            spo2_lowest=ls.get("spo2_lowest"),
        )
        legacy = evaluate_legacy_risk(r_inp)
        legacy_p = _LEGACY_TO_P[legacy.priority]

        bridge = evaluate_day_for_host(
            session, day, settings, sd=sd, baselines=baselines, acwr_snap=snap, lifestyle=ls
        )
        if bridge.readiness.data_tier is DataTier.TIER_0_SUBJECTIVE_ONLY:
            tier0_skipped += 1
        new_p = _LEGACY_TO_P[bridge.host_priority]
        matrix[f"{legacy_p}->{new_p}"] += 1

        entry = {
            "date": day.isoformat(),
            "legacy_priority": legacy_p,
            "legacy_host_level": legacy.priority.value,
            "new_priority": new_p,
            "sse_core_priority": bridge.arbitration.highest_priority,
            "readiness_score": bridge.readiness.score,
            "parasympathetic_saturation": bridge.readiness.parasympathetic_saturation,
            "aerobic_acwr_28d": bridge.aerobic_acwr,
            "strength_acwr_28d": bridge.strength_acwr,
            "legacy_rules": legacy.triggered_rules,
            "new_notes": [
                *bridge.acute_redline_triggers,
                *bridge.arbitration.arbitration_notes,
            ],
            "concurrent_guardrails": bridge.concurrent_guardrails,
            "acute_redline_triggers": bridge.acute_redline_triggers,
            "in_activity_env": bridge.in_activity_env,
        }
        if legacy_p != new_p or bridge.readiness.parasympathetic_saturation:
            diffs.append(entry)
        if new_p in ("P1", "P2") or legacy_p in ("P1", "P2"):
            high_risk_days.append(entry)

    return {
        "total_days": len(rows),
        "tier0_no_wearable_days": tier0_skipped,
        "changed_days": sum(1 for d in diffs if d["legacy_priority"] != d["new_priority"]),
        "parasympathetic_saturation_days": sum(
            1 for d in diffs if d["parasympathetic_saturation"]
        ),
        "transition_matrix": dict(sorted(matrix.items())),
        "diffs": diffs,
        "high_risk_days": sorted(high_risk_days, key=lambda x: x["date"], reverse=True),
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Shadow diff CLI: Legacy v1.3.0 vs sse_bridge v2.3.0")
    ap.add_argument("--limit", type=int, default=470, help="最多对比最近多少天（默认 470）")
    ap.add_argument("--from", dest="date_from", type=str, default=None, help="起始日期 YYYY-MM-DD")
    ap.add_argument("--to", dest="date_to", type=str, default=None, help="结束日期 YYYY-MM-DD")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = get_settings()
    d_from = dt.date.fromisoformat(args.date_from) if args.date_from else None
    d_to = dt.date.fromisoformat(args.date_to) if args.date_to else None
    with Session(engine) as session:
        res = run_shadow_diff(
            session, settings, limit=args.limit, date_from=d_from, date_to=d_to
        )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(
        f"=== Shadow Diff Summary (days={res['total_days']}, "
        f"changed={res['changed_days']}, para_sat={res['parasympathetic_saturation_days']}) ==="
    )
    print("Transition Matrix:", json.dumps(res["transition_matrix"], ensure_ascii=False))
    print("\nTop High-Risk / Transition Days (latest 20):")
    for row in res["high_risk_days"][:20]:
        print(
            f"  {row['date']} | {row['legacy_priority']} -> {row['new_priority']} "
            f"| aer28={row['aerobic_acwr_28d']} str28={row['strength_acwr_28d']} "
            f"| para_sat={row['parasympathetic_saturation']} | notes={row['new_notes'][:2]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
