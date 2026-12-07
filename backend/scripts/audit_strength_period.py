"""生成指定日期区间内全部力量训练的逐动作核对报告（阶段 1：只读核对，不改口径）。

用法：
    python scripts/audit_strength_period.py --since 2026-10-01 --until 2026-12-31 --out report.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.config import get_settings  # noqa: E402
from app.domain.strength import assessment, catalog, exercises, muscles, notes  # noqa: E402
from app.storage.activity_source import load_fit_messages  # noqa: E402


def _latest_weight_kg(raw_garmin: Path, day_str: str) -> float | None:
    wdir = raw_garmin / "weight"
    if not wdir.exists():
        return None
    candidates = sorted(p for p in wdir.glob("*.json") if p.stem <= day_str)
    for p in reversed(candidates):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(doc, dict) and doc.get("weight"):
            return round(float(doc["weight"]) / 1000.0, 2)
    return None


def _fit_key_groups(fit_sets: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in fit_sets:
        if row.get("set_type") != "active":
            continue
        raw_cat = row.get("category")
        if isinstance(raw_cat, (list, tuple)) and raw_cat:
            raw_cat = raw_cat[0]
        raw_sub = row.get("category_subtype")
        if isinstance(raw_sub, (list, tuple)) and raw_sub:
            raw_sub = raw_sub[0]
        cat = str(raw_cat or "").upper() or "UNKNOWN"
        sub = notes.decode_sub(raw_cat, raw_sub)
        key = f"{cat}/{sub}"
        groups.setdefault(key, []).append(
            {
                "reps": int(row.get("repetitions") or 0),
                "dur": round(float(row.get("duration") or 0.0), 1),
                "weight": round(float(row.get("weight") or 0.0), 2),
            }
        )
    return groups


def _match_fit_rows(
    fit_by_key: dict[str, list[dict[str, Any]]],
    cat: str,
    sub: str,
) -> tuple[str, list[dict[str, Any]]]:
    exact = f"{cat}/{sub}"
    if exact in fit_by_key:
        return exact, fit_by_key[exact]
    cands = [k for k in fit_by_key if k.startswith(f"{cat}/")]
    if len(cands) == 1:
        return cands[0], fit_by_key[cands[0]]
    return "", []


def _format_fit_detail(rows: list[dict[str, Any]], has_fit: bool) -> str:
    if not has_fit:
        return "缺 FIT 文件"
    if not rows:
        return "FIT 无对应 active 组"
    parts = []
    for r in rows:
        reps = r["reps"]
        w = r["weight"]
        dur = r["dur"]
        w_str = f"@{w:g}kg" if w > 0 else ""
        if reps > 0:
            parts.append(f"{reps}次{w_str}")
        else:
            parts.append(f"{dur:g}s{w_str}")
    return " / ".join(parts)


def build_report(since: dt.date, until: dt.date, raw_garmin: Path) -> str:
    act_dir = raw_garmin / "activities"
    user_moves = notes.load_moves()
    corr = notes.load_corrections()
    act_corrs = corr.get("activities") or {}
    global_excl = set(corr.get("excludeSubs") or [])
    single_side = set(corr.get("singleSide") or [])

    sessions: list[tuple[str, dict[str, Any]]] = []
    for p in sorted(act_dir.glob("*.json")):
        try:
            day = dt.date.fromisoformat(p.stem)
        except ValueError:
            continue
        if day < since or day > until:
            continue
        try:
            items = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(items, list):
            continue
        for a in items:
            if (
                isinstance(a, dict)
                and (a.get("activityType") or {}).get("typeKey") == "strength_training"
            ):
                sessions.append((p.stem, a))

    anomalies: list[dict[str, str]] = []
    session_blocks: list[str] = []

    for day_str, a in sessions:
        aid = str(a.get("activityId"))
        name = str(a.get("activityName") or "")
        dur_min = round(float(a.get("duration") or 0.0) / 60.0, 1)
        bw_kg = _latest_weight_kg(raw_garmin, day_str)
        sum_sets = a.get("summarizedExerciseSets") or []
        fit = load_fit_messages(raw_garmin, aid, {"set"})
        has_fit = fit.source == "present"
        fit_sets = fit.by_type.get("set", [])
        fit_by_key = _fit_key_groups(fit_sets)
        extra_excl = set((act_corrs.get(aid) or {}).get("exclude") or [])
        move_overrides = (act_corrs.get(aid) or {}).get("moves") or {}

        total_iwvl, iwvl_detail = exercises.compute_iwvl(sum_sets, bw_kg)

        warmup_count = 0
        rows_md: list[str] = []
        for s in sum_sets:
            cat = str(s.get("category") or "")
            sub = str(s.get("subCategory") or "")
            key = f"{cat}/{sub}"
            if cat == "WARM_UP":
                warmup_count += 1
                continue

            info = exercises.entry(key)
            tier = info["tier"]
            mode = info["mode"]
            mult = float(info["e1rm_weight_multiplier"])
            inc_bw = bool(info["e1rm_include_bw"])
            bw_f = float(info["bw_factor"])
            iso_f = float(info["iso_factor"])

            sets_n = int(s.get("sets") or 0)
            reps = int(s.get("reps") or 0)
            dur_s = round(float(s.get("duration") or 0.0) / 1000.0, 1)
            max_w = round(float(s.get("maxWeight") or 0.0) / 1000.0, 2)
            vol = round(float(s.get("volume") or 0.0) / 1000.0, 1)

            single_iwvl, _ = exercises.compute_iwvl([s], bw_kg)
            eff_w, e_bw, e_bwf = exercises.effective_e1rm_load(
                key, max_w if max_w > 0 else None, bw_kg
            )
            reps_per_set = (reps / sets_n) if sets_n > 0 and reps > 0 else 0.0
            e1rm_val, e1rm_reason = (None, None)
            if reps_per_set > 0:
                e1rm_val, e1rm_reason = assessment.estimate_e1rm(
                    eff_w,
                    reps_per_set,
                    is_compound=info["is_compound"],
                    is_bodyweight=e_bw,
                    body_weight_kg=bw_kg,
                    bw_factor=e_bwf,
                )

            fit_matched_key, fit_rows = _match_fit_rows(fit_by_key, cat, sub)
            fit_desc = _format_fit_detail(fit_rows, has_fit)

            my_zh = user_moves.get(key) or user_moves.get(f"{cat}/") or "—"
            off_zh = catalog.official_name_zh(key) or "—"
            hit = muscles.lookup(key)
            p_mus = "、".join(m.zh for m in hit.primary) or "—"
            s_mus = "、".join(m.zh for m in hit.secondary) or "—"

            flags: list[str] = []
            if not has_fit:
                flags.append("⚠️ 缺FIT逐组明细")
            if key in global_excl or key in extra_excl:
                flags.append("ℹ️ 规则剔除")
            if key in move_overrides:
                flags.append(f"📝 已有修正: {move_overrides[key]}")
            if key in single_side or f"{cat}/" in single_side:
                flags.append("↔️ 单侧口径")
            if tier == "pending":
                flags.append("🚨 pending未计入")
            if tier == "counted" and mode == "machine" and vol <= 0:
                flags.append("⚠️ 0负荷剔除(machine无重)")
            if mode == "isometric" and reps > 0 and key not in move_overrides:
                flags.append("⚠️ 静力/动态冲突(reps>0)")
            if mult != 1.0 or (tier == "pending" and max_w > 0):
                flags.append("⚠️ 单双哑铃/杠铃待核")
                if mult > 1.0 and max_w > 0:
                    flags.append(f"⚠️ 口径割裂(mult={mult:g}仅算e1RM未算IWVL)")
            if fit_matched_key and fit_matched_key != key:
                flags.append(f"ℹ️ FIT键={fit_matched_key}")
            if hit.source == "none":
                flags.append("⚠️ 缺肌群映射")
            if my_zh == "—" and off_zh == "—":
                flags.append("⚠️ 缺中文名")

            flag_str = "<br/>".join(flags) if flags else "✅ 正常"
            if any(f.startswith("⚠️") or f.startswith("🚨") for f in flags):
                anomalies.append(
                    {
                        "date": day_str,
                        "aid": aid,
                        "activity": name,
                        "key": key,
                        "zh": my_zh if my_zh != "—" else off_zh,
                        "max_w": f"{max_w:g}kg" if max_w > 0 else "0",
                        "mult": f"×{mult:g}",
                        "flags": "；".join(
                            f for f in flags if f.startswith("⚠️") or f.startswith("🚨")
                        ),
                    }
                )

            cfg_str = f"{tier}/{mode}"
            if mode == "bodyweight":
                cfg_str += f" (bw={bw_f})"
            elif mode == "isometric":
                cfg_str += f" (iso={iso_f})"
            if mult != 1.0 or inc_bw:
                cfg_str += f" [mult={mult:g}, inc_bw={inc_bw}]"

            e1rm_str = f"{e1rm_val}kg" if e1rm_val is not None else (e1rm_reason or "—")
            rows_md.append(
                "| "
                + " | ".join(
                    [
                        f"`{key}`",
                        f"{my_zh} / {off_zh}",
                        f"{sets_n}组 / {reps}次 / {dur_s}s",
                        fit_desc,
                        f"{max_w:g}kg / {vol:g}",
                        cfg_str,
                        f"IWVL={single_iwvl} / effW={eff_w} / e1RM={e1rm_str}",
                        f"主:{p_mus} / 次:{s_mus}",
                        flag_str,
                    ]
                )
                + " |"
            )

        # 检查 FIT 中有但 summarizedExerciseSets 里没有的动作
        sum_keys = {f"{s.get('category') or ''}/{s.get('subCategory') or ''}" for s in sum_sets}
        fit_only = sorted(
            k for k in fit_by_key if not k.startswith("WARM_UP/") and k not in sum_keys
        )
        fit_only_note = (
            f"\n> ℹ️ FIT 独有未入汇总动作：{', '.join(f'`{k}`' for k in fit_only)}\n"
            if fit_only
            else ""
        )

        fit_state = "✅ 有" if has_fit else "❌ 缺失（仅汇总）"
        header = (
            f"### {day_str} · {name}（ID `{aid}`）\n"
            f"- 时长：{dur_min} min ｜ 体重基数：{bw_kg} kg ｜ 汇总 IWVL：**{total_iwvl}** ｜ "
            f"FIT 逐组：{fit_state} ｜ 已折叠热身项：{warmup_count}\n"
            f"{fit_only_note}\n"
            "| Garmin 键 | 项目中文 / 官方中文 | 汇总(组/次/秒) | FIT 逐组明细 "
            "| maxW / vol | 当前口径 | 负荷 / effW / e1RM | 肌群 | 疑点与标记 |\n"
            "|---|---|---|---|---|---|---|---|---|\n"
        )
        session_blocks.append(header + "\n".join(rows_md))

    # 汇总头部
    range_str = f"{since.isoformat()} ~ {until.isoformat()}"
    gen_ts = dt.datetime.now().isoformat(timespec="seconds")
    lines: list[str] = [
        f"# 2026 年 10–12 月力量训练全量逐动作核对报告（{range_str}）",
        "",
        f"> 生成时间：{gen_ts} ｜ 总场次：**{len(sessions)}** 场 "
        "｜ 阶段 1 只读核对（尚未修改 `exercises.json` / `corrections.json`）",
        "",
        "## 一、待您核对的疑点汇总",
        "",
        "以下条目由脚本自动标出（含全部带负重动作、0负荷剔除、单双哑铃倍率疑点、"
        "口径割裂、静力/动态冲突及缺肌群/缺FIT）：",
        "",
        "| 日期 | 训练 | 动作键 | 中文名 | Garmin maxW | 当前倍率 | 疑点说明 |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in anomalies:
        lines.append(
            f"| {item['date']} | {item['activity']} (`{item['aid']}`) | `{item['key']}` "
            f"| {item['zh']} | {item['max_w']} | {item['mult']} | {item['flags']} |"
        )

    lines.extend(["", "## 二、逐场逐动作明细（共 21 场）", ""])
    lines.extend(session_blocks)
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="生成力量训练核对报告")
    ap.add_argument("--since", default="2026-10-01")
    ap.add_argument("--until", default="2026-12-31")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    settings = get_settings()
    raw_garmin = Path(settings.raw_data_dir) / "garmin"
    md = build_report(
        dt.date.fromisoformat(args.since),
        dt.date.fromisoformat(args.until),
        raw_garmin,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    print(f"[ok] wrote {out_path} ({len(md)} chars)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
