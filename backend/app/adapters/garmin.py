"""Garmin Connect 适配器（CN 区）：鉴权、原始数据同步/滚动刷新、标准化、课程工作流。"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.domain import load as load_domain
from app.domain.dates import local_today
from app.domain.garmin_standardize import (
    _epoch_ms_to_local as _epoch_ms_to_local,
)
from app.domain.garmin_standardize import (
    _grams_to_kg as _grams_to_kg,
)
from app.domain.garmin_standardize import (
    _int,
    standardize_day,
)
from app.domain.load import compute_day
from app.errors import AppError
from app.schemas.domain import RawDailyRef, StandardDaily
from app.schemas.enums import ErrorCode
from app.storage.activity_source import load_laps
from app.storage.raw_store import load_raw_dataset, load_raw_weight_list

logger = logging.getLogger("hs.adapters.garmin")

# 声明式数据集拉取表：dataset -> (client 方法名, 是否双日期参数) | None（weight 特殊提取）
_DATASET_FETCH_SPEC: dict[str, tuple[str, bool] | None] = {
    "daily_summary": ("get_user_summary", False),
    "sleep": ("get_sleep_data", False),
    "hrv": ("get_hrv_data", False),
    "heart_rate": ("get_heart_rates", False),
    "body_battery": ("get_body_battery", True),
    "stress": ("get_stress_data", False),
    "spo2": ("get_spo2_data", False),
    "respiration": ("get_respiration_data", False),
    "weight": None,
    "lifestyle_logging": ("get_lifestyle_logging_data", False),
    "hydration": ("get_hydration_data", False),
    "training_readiness": ("get_training_readiness", False),
    "training_status": ("get_training_status", False),
    "max_metrics": ("get_max_metrics", False),
    "fitness_age": ("get_fitnessage_data", False),
    "endurance_score": ("get_endurance_score", True),
    "hill_score": ("get_hill_score", True),
    "rhr_daily": ("get_rhr_day", False),
    "steps_data": ("get_steps_data", False),
    "floors": ("get_floors", False),
    "intensity_minutes": ("get_intensity_minutes_data", False),
    "calories_daily": ("get_calories_daily", True),
    "all_day_events": ("get_all_day_events", False),
    "activities": ("get_activities_by_date", True),
}

DATASETS: tuple[str, ...] = tuple(_DATASET_FETCH_SPEC)

_STANDARDIZE_SOURCES: tuple[str, ...] = (
    "daily_summary", "sleep", "hrv", "spo2", "respiration", "weight",
)

ROLLING_HEALTH_DATASETS: tuple[str, ...] = (
    *_STANDARDIZE_SOURCES, "lifestyle_logging", "stress", "body_battery",
)

OPTIONAL_DATASETS: frozenset[str] = frozenset({
    "activities", "weight", "lifestyle_logging", "hydration", "training_readiness",
    "training_status", "max_metrics", "fitness_age", "endurance_score", "hill_score",
    "rhr_daily", "steps_data", "floors", "intensity_minutes", "calories_daily", "all_day_events",
})

_OUTDOOR_GPS_TYPES: frozenset[str] = frozenset({
    "running", "trail_running", "track_running", "cycling", "road_biking",
    "gravel_cycling", "mountain_biking", "hiking", "walking", "open_water_swimming",
})


def is_outdoor_gps_activity(activity: dict[str, Any]) -> bool:
    """判断一条 Garmin 活动是否为室外 GPS 活动（仅这类活动才具备云端气象站天气）。"""
    if not isinstance(activity, dict) or activity.get("activityId") is None:
        return False
    if activity.get("startLatitude") is not None and activity.get("startLongitude") is not None:
        return True
    if bool(activity.get("hasPolyline")):
        return True
    tkey = str((activity.get("activityType") or {}).get("typeKey") or "").lower()
    return tkey in _OUTDOOR_GPS_TYPES and activity.get("indoor") is not True


# 最近 N 天允许被云端覆盖（旧版留痕 _superseded/），更早历史冻结
RAW_REFRESH_WINDOW_DAYS = 5
SUPERSEDED_RETENTION_DAYS = 30


def prune_superseded(
    raw_root: Path, *, keep_days: int = SUPERSEDED_RETENTION_DAYS, today: dt.date | None = None
) -> int:
    """清理 ``<raw_root>/_superseded/`` 中超过 ``keep_days`` 天的旧版覆盖备份。"""
    root = raw_root / "_superseded"
    if not root.exists() or keep_days <= 0:
        return 0
    cutoff = (today or local_today()) - dt.timedelta(days=keep_days)
    removed = 0
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        file_day: dt.date | None = None
        try:
            file_day = dt.date.fromisoformat(p.name[:10])
        except ValueError:
            try:
                file_day = dt.datetime.fromtimestamp(
                    p.stat().st_mtime, tz=ZoneInfo("Asia/Shanghai")
                ).date()
            except OSError:
                continue
        if file_day < cutoff:
            p.unlink(missing_ok=True)
            removed += 1
    return removed


@dataclass(slots=True)
class GarminSyncResult:
    """单日同步结果（用于任务状态机判定 partial / success / failed）。"""

    date: dt.date
    fetched: list[str] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    superseded: list[str] = field(default_factory=list)
    frozen: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not self.missing

    @property
    def status(self) -> str:
        if self.errors and not self.written:
            return "failed"
        if self.errors or self.missing:
            return "partial"
        return "success"


def _default_plugin_session() -> Path:
    return Path(
        os.environ.get(
            "GARMIN_SESSION",
            os.path.expanduser(
                "~/AppData/Local/dsh-plugin-garmin-connect/accounts/personal-cn.session.json"
            ),
        )
    )


def _pick_latest_weight(records: list[Any]) -> dict[str, Any] | None:
    """从 Garmin ``dateWeightList`` 选取当日最新一条有效体重（优先实测记录）。"""
    valid = [r for r in records if isinstance(r, dict) and r.get("weight") is not None]
    if not valid:
        return None
    measured = [r for r in valid if str(r.get("sourceType") or "").upper() != "USER_SETTING"]
    pool = measured or valid

    def _ts(item: dict[str, Any]) -> int:
        v = item.get("timestampGMT")
        v = item.get("date") if v is None else v
        try:
            return int(v) if v is not None else 0
        except (TypeError, ValueError):
            return 0

    return max(pool, key=_ts)


def _merge_activities(old: Any, new: Any) -> Any:
    """按 ``activityId`` 取并集（新值覆盖旧值，保留本地已有但云端未返回的活动）。"""
    if not isinstance(new, list) or not isinstance(old, list) or not old:
        return new
    merged: dict[str, Any] = {}
    for batch in (old, new):
        for item in batch:
            if isinstance(item, dict) and item.get("activityId") is not None:
                merged[str(item["activityId"])] = item
    return list(merged.values())


class GarminAdapter:
    """Garmin Connect 适配器（CN 区）。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.raw_root = Path(settings.raw_data_dir) / "garmin"
        self.tokenstore = Path(settings.garmin_tokenstore) / "tokens.json"
        self._client: Any | None = None

    # ---- 鉴权 ----
    def bootstrap_tokenstore(self) -> None:
        """若 tokenstore 不存在，从插件 session 引导生成。"""
        if self.tokenstore.exists():
            return
        session_path = _default_plugin_session()
        if not session_path.exists():
            raise AppError(
                ErrorCode.EXTERNAL_UNKNOWN,
                "Garmin 鉴权不可用：既无 tokenstore，也未找到插件 session",
                {"session": str(session_path)},
            )
        s = json.loads(session_path.read_text(encoding="utf-8"))
        tokens = s.get("tokens", {})
        store = {
            "di_token": tokens.get("accessToken"),
            "di_refresh_token": tokens.get("refreshToken"),
            "di_client_id": s.get("clientId"),
        }
        if not store["di_refresh_token"] or not store["di_client_id"]:
            raise AppError(ErrorCode.EXTERNAL_UNKNOWN, "插件 session 缺少 refreshToken / clientId")
        self.tokenstore.parent.mkdir(parents=True, exist_ok=True)
        self.tokenstore.write_text(json.dumps(store), encoding="utf-8")
        logger.info("已从插件 session 引导 Garmin tokenstore: %s", self.tokenstore)

    def client(self) -> Any:
        """惰性登录并缓存客户端。"""
        if self._client is not None:
            return self._client
        from garminconnect import Garmin

        self.bootstrap_tokenstore()
        pwd = (
            self.settings.garmin_password.get_secret_value()
            if self.settings.garmin_password
            else None
        )
        g = Garmin(email=self.settings.garmin_email, password=pwd, is_cn=self.settings.garmin_is_cn)
        try:
            g.login(tokenstore=str(self.tokenstore))
        except Exception as e:  # noqa: BLE001
            raise AppError(
                ErrorCode.EXTERNAL_UNKNOWN, f"Garmin 登录失败：{e}", {"type": type(e).__name__}
            ) from e
        self._client = g
        return g

    # ---- 原始数据落盘 ----
    def _raw_path(self, dataset: str, day: dt.date) -> Path:
        return self.raw_root / dataset / f"{day.isoformat()}.json"

    def _superseded_path(self, dataset: str, day: dt.date, ext: str = "json") -> Path:
        stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S%f")
        return self.raw_root / "_superseded" / dataset / f"{day.isoformat()}.{stamp}.{ext}"

    def _write_payload(self, dataset: str, day: dt.date, payload: Any) -> None:
        p = self._raw_path(dataset, day)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _write_raw(self, dataset: str, day: dt.date, payload: Any) -> bool:
        """严格 append-only 写入原始 JSON，已存在不覆盖。"""
        if self._raw_path(dataset, day).exists():
            return False
        self._write_payload(dataset, day, payload)
        return True

    def read_raw(self, dataset: str, day: dt.date) -> Any | None:
        """读取原始 JSON；文件损坏抛 ``E_DATA_CORRUPT``。"""
        p = self._raw_path(dataset, day)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise AppError(
                ErrorCode.DATA_CORRUPT,
                f"原始数据文件损坏：{dataset}/{day.isoformat()}",
                {"path": str(p), "error": str(e)},
            ) from e

    def refresh_raw(
        self,
        dataset: str,
        day: dt.date,
        payload: Any,
        *,
        window_days: int = RAW_REFRESH_WINDOW_DAYS,
        today: dt.date | None = None,
    ) -> tuple[str, Any | None]:
        """滚动窗口写入：返回 ``(written|superseded|frozen|same, 旧 payload)``。"""
        path = self._raw_path(dataset, day)
        if not path.exists():
            self._write_payload(dataset, day, payload)
            return "written", None
        old = self.read_raw(dataset, day)
        cutoff = (today or local_today(self.settings)) - dt.timedelta(days=window_days - 1)
        if day < cutoff:
            return "frozen", old
        if old == payload:
            return "same", old
        dst = self._superseded_path(dataset, day)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
        self._write_payload(dataset, day, payload)
        prune_superseded(self.raw_root, keep_days=30, today=today)
        return "superseded", old

    # ---- 同步 ----
    def _fetch(self, g: Any, dataset: str, day: dt.date) -> Any:
        d = day.isoformat()
        if dataset not in _DATASET_FETCH_SPEC:
            raise AppError(ErrorCode.VALIDATION, f"未知数据集：{dataset}")
        spec = _DATASET_FETCH_SPEC[dataset]
        if spec is None:
            comp = g.get_body_composition(d, d) or {}
            return _pick_latest_weight(comp.get("dateWeightList") or [])
        method_name, is_range = spec
        fn = getattr(g, method_name)
        return fn(d, d) if is_range else fn(d)

    def _sync_core(
        self,
        day: dt.date,
        *,
        datasets: list[str] | tuple[str, ...] | None,
        refresh_mode: bool,
        window_days: int = RAW_REFRESH_WINDOW_DAYS,
    ) -> tuple[GarminSyncResult, dict[str, tuple[Any, Any]]]:
        result = GarminSyncResult(date=day)
        changed: dict[str, tuple[Any, Any]] = {}
        targets = list(datasets or DATASETS)
        label = "重拉" if refresh_mode else "同步"
        try:
            g = self.client()
        except Exception as e:  # noqa: BLE001 — 客户端失败吸收为全数据集失败，不阻断下游
            msg = f"{type(e).__name__}: {e}"
            for ds in targets:
                result.errors[ds] = msg
            logger.error(
                "Garmin %s %s: 客户端初始化失败，全部 %d 个数据集标记为失败 —— %s",
                label, day, len(targets), msg,
            )
            return result, changed

        for ds in targets:
            try:
                payload = self._fetch(g, ds, day)
            except Exception as e:  # noqa: BLE001
                result.errors[ds] = f"{type(e).__name__}: {e}"
                continue
            if payload is None or payload == {} or payload == []:
                (result.fetched if ds in OPTIONAL_DATASETS else result.missing).append(ds)
                continue
            result.fetched.append(ds)

            if ds == "activities":
                try:
                    payload = _merge_activities(self.read_raw("activities", day), payload)
                except AppError as e:
                    result.errors[ds] = f"{type(e).__name__}: {e}"
                    continue
                if isinstance(payload, list):
                    self._sync_outdoor_activity_weather(g, payload)

            if refresh_mode:
                state, old = self.refresh_raw(ds, day, payload, window_days=window_days)
                if state == "written":
                    result.written.append(ds)
                elif state == "superseded":
                    result.superseded.append(ds)
                    changed[ds] = (old, payload)
                elif state == "frozen":
                    result.frozen.append(ds)
                    if old != payload:
                        changed[ds] = (old, payload)
                else:
                    result.skipped.append(ds)
            elif ds in ("activities", "lifestyle_logging"):
                try:
                    state, _ = self.refresh_raw(ds, day, payload)
                except AppError as e:
                    result.errors[ds] = f"{type(e).__name__}: {e}"
                    continue
                dest = result.written if state in ("written", "superseded") else result.skipped
                dest.append(ds)
            else:
                (result.written if self._write_raw(ds, day, payload) else result.skipped).append(ds)

        if refresh_mode:
            logger.info(
                "Garmin 重拉 %s: written=%d superseded=%d frozen=%d same=%d missing=%d errors=%d",
                day, len(result.written), len(result.superseded), len(result.frozen),
                len(result.skipped), len(result.missing), len(result.errors),
            )
        else:
            logger.info(
                "Garmin 同步 %s: status=%s written=%d skipped=%d missing=%d errors=%d",
                day, result.status, len(result.written), len(result.skipped),
                len(result.missing), len(result.errors),
            )
        return result, changed

    def sync_day(
        self, day: dt.date, *, datasets: list[str] | tuple[str, ...] | None = None
    ) -> GarminSyncResult:
        """同步单日数据集；逐项容错，不覆盖历史（activities/lifestyle_logging 走滚动刷新）。"""
        return self._sync_core(day, datasets=datasets, refresh_mode=False)[0]

    def refresh_day(
        self,
        day: dt.date,
        *,
        window_days: int = RAW_REFRESH_WINDOW_DAYS,
        datasets: list[str] | tuple[str, ...] | None = None,
    ) -> tuple[GarminSyncResult, dict[str, tuple[Any, Any]]]:
        """重拉单日并按滚动窗口覆盖；返回 ``(结果, {dataset: (旧, 新)})``。"""
        return self._sync_core(day, datasets=datasets, refresh_mode=True, window_days=window_days)

    def download_wellness_zip(self, day: dt.date) -> bytes | None:
        """下载单日健康快照 ZIP（含逐分钟 ``*_WELLNESS.fit``）。"""
        data = self.client().download_health_snapshot(day.isoformat())
        return bytes(data) if isinstance(data, (bytes, bytearray)) and data else None

    def _activity_weather_path(self, activity_id: str | int) -> Path:
        return self.raw_root / "activity_weather" / f"{activity_id}.json"

    def sync_activity_weather(
        self, activity_id: str | int, *, force: bool = False, client_obj: Any | None = None
    ) -> bool:
        """拉取单条活动官方天气并归档至 ``raw/garmin/activity_weather/{id}.json``。"""
        aid = str(activity_id).strip()
        if not aid:
            return False
        path = self._activity_weather_path(aid)
        if path.exists() and not force:
            return False
        g = client_obj if client_obj is not None else self.client()
        payload = g.get_activity_weather(aid)
        if not isinstance(payload, dict) or not payload:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return True

    def _sync_outdoor_activity_weather(self, g: Any, activities: list[Any]) -> None:
        """对当日室外 GPS 活动尽力拉取官方天气，失败只记录 warning，不阻断日同步。"""
        for act in activities:
            if not is_outdoor_gps_activity(act):
                continue
            aid = str(act["activityId"])
            try:
                self.sync_activity_weather(aid, client_obj=g)
            except Exception as e:  # noqa: BLE001
                logger.warning("Garmin 活动天气拉取跳过 (activity_id=%s): %s", aid, e)

    def refresh_health_snapshot(
        self,
        day: dt.date,
        *,
        window_days: int = RAW_REFRESH_WINDOW_DAYS,
        force: bool = False,
        today: dt.date | None = None,
    ) -> str:
        """按滚动窗口（或 ``force=True``）拉取更新 ``health_snapshot/<date>.zip``。"""
        path = self.raw_root / "health_snapshot" / f"{day.isoformat()}.zip"
        cutoff = (today or local_today(self.settings)) - dt.timedelta(days=window_days - 1)
        if path.exists() and not force and day < cutoff:
            return "frozen"
        payload = self.download_wellness_zip(day)
        if not payload:
            return "empty"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
            return "written"
        if path.read_bytes() == payload:
            return "same"
        dst = self._superseded_path("health_snapshot", day, ext="zip")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
        path.write_bytes(payload)
        prune_superseded(self.raw_root, keep_days=30, today=today)
        return "superseded"

    # ---- 标准化 ----
    def _source_refs(self, day: dt.date) -> list[RawDailyRef]:
        refs: list[RawDailyRef] = []
        for ds in _STANDARDIZE_SOURCES:
            p = self._raw_path(ds, day)
            if not p.exists():
                continue
            try:
                rel = p.relative_to(self.settings.raw_data_dir)
            except ValueError:
                rel = p
            refs.append(
                RawDailyRef(
                    source="garmin",
                    dataset=ds,
                    date=day,
                    path=rel.as_posix(),
                    fetched_at=dt.datetime.fromtimestamp(p.stat().st_mtime),
                )
            )
        return refs

    def standardize(self, day: dt.date) -> StandardDaily:
        """把原始 JSON 归一化为 ``StandardDaily``。"""
        return standardize_day(
            day,
            summary=self.read_raw("daily_summary", day),
            sleep=self.read_raw("sleep", day),
            hrv=self.read_raw("hrv", day),
            spo2=self.read_raw("spo2", day),
            resp=self.read_raw("respiration", day),
            weight_raw=self.read_raw("weight", day),
            source_refs=self._source_refs(day),
        )

    def standardize_activities(
        self,
        day: dt.date,
        sd: StandardDaily | None = None,
        *,
        body_weight_kg: float | None = None,
        max_hr: int | None = None,
        rest_hr: int | None = None,
    ) -> load_domain.DailyLoad:
        """当日活动 → 负荷（逐活动先标准化再按类型汇总）。"""
        raw = self.read_raw("activities", day)
        if not isinstance(raw, list) or not raw:
            return load_domain.aggregate.aggregate([], day)
        sd = sd or self.standardize(day)
        laps_by_activity = {
            str(act.get("activityId")): load_laps(self.raw_root, str(act.get("activityId")))
            for act in raw
            if act.get("activityId") is not None
        }
        return compute_day(
            raw,
            day,
            max_hr=max_hr if max_hr is not None else self.settings.hr_max_bpm,
            rest_hr=rest_hr if rest_hr is not None else self.settings.hr_rest_bpm,
            body_weight_kg=body_weight_kg if body_weight_kg is not None else sd.weight_kg,
            laps_by_activity=laps_by_activity,
        )

    # ---- 课程工作流 ----
    def _call_client(self, action: str, fn: Callable[[Any], Any]) -> Any:
        try:
            return fn(self.client())
        except Exception as e:  # noqa: BLE001
            raise AppError(ErrorCode.EXTERNAL_UNKNOWN, f"Garmin {action}失败：{e}") from e

    def upload_workout(self, payload: dict) -> int:
        res = self._call_client("课程上传", lambda c: c.upload_workout(payload))
        return int(res["workoutId"])

    def update_workout(self, workout_id: int, payload: dict) -> int:
        res = self._call_client("课程更新", lambda c: c.update_workout(str(workout_id), payload))
        return int(res.get("workoutId", workout_id))

    def delete_workout(self, workout_id: int) -> None:
        """删除课程前先取消可见排期，避免孤儿排期。"""
        for sid in self._scheduled_ids(workout_id):
            try:
                self.unschedule_workout(sid)
                logger.info("删除课程 %s 前已取消排期 %s", workout_id, sid)
            except AppError as e:
                logger.warning("取消排期 %s 失败（继续删除课程）：%s", sid, e.message)
        self._call_client("课程删除", lambda c: c.delete_workout(str(workout_id)))

    def _scheduled_ids(self, workout_id: int) -> list[int]:
        ids = [
            int(it["scheduledWorkoutId"])
            for it in self.upcoming_schedules()
            if _int(it.get("workoutId")) == workout_id and _int(it.get("scheduledWorkoutId"))
        ]
        today = local_today(self.settings)
        next_ym = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        for year, month in ((today.year, today.month), next_ym):
            try:
                items = self.get_scheduled_workouts(year, month)
            except AppError as e:
                logger.warning("查询 %s-%02d 排期失败：%s", year, month, e.message)
                continue
            ids.extend(
                int(it["id"])
                for it in items
                if str(it.get("itemType")) == "workout"
                and _int(it.get("workoutId")) == workout_id
                and _int(it.get("id"))
            )
        return sorted(set(ids))

    def upcoming_schedules(self) -> list[dict]:
        """查询即将到来的排期（含孤儿排期）；失败返回空列表。"""
        try:
            res = self.client().connectapi("/workout-service/schedule/upcoming")
        except Exception as e:  # noqa: BLE001
            logger.warning("查询 upcoming 排期失败：%s", e)
            return []
        return list(res) if isinstance(res, list) else []

    def schedule_workout(self, workout_id: int, day: dt.date) -> int:
        res = self._call_client(
            "排期", lambda c: c.schedule_workout(str(workout_id), day.isoformat())
        )
        return int(res.get("workoutScheduleId") or res.get("id") or 0)

    def get_scheduled_workouts(self, year: int, month: int) -> list[dict]:
        """查询某月（自然月 1-12）已排期课程。"""
        res = self._call_client("排期查询", lambda c: c.get_scheduled_workouts(year, month))
        items = res.get("calendarItems", res) if isinstance(res, dict) else list(res)
        return list(items or [])

    def unschedule_workout(self, scheduled_id: int) -> None:
        self._call_client("取消排期", lambda c: c.unschedule_workout(str(scheduled_id)))


__all_raw_helpers__ = (load_raw_dataset, load_raw_weight_list)
