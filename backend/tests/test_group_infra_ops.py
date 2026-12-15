"""合并测试组 1：部署配置、日志、Request ID、钉钉推送、和风天气、LLM/隐私与运维健康检查。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import inspect
import io
import json
import logging
import logging.config
import subprocess
import time
import urllib.error
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine, select

from app.adapters.dingtalk import DingTalkClient, sign_dingtalk, signed_url
from app.adapters.llm import DEFAULT_SCOPE, LlmAdapter, _parse_json
from app.adapters.weather import WeatherAdapter
from app.api import ops as ops_api
from app.api import reports as api_reports
from app.config import Settings
from app.db.models import AuditEventRow, DailyReportRow, TrainingSessionRow
from app.domain.quality import grade
from app.domain.risk import RiskInput, evaluate
from app.errors import AppError
from app.logging_conf import (
    LOG_FORMAT,
    LOGGER_NAMESPACES,
    REQUEST_ID_HEADER,
    ContextFilter,
    log_context,
    normalize_request_id,
    setup_logging,
)
from app.middleware.request_id import SLOW_MS, RequestIdMiddleware
from app.schemas.domain import (
    AcwrSnapshot,
    DailyReport,
    DataQualityReport,
    RiskAssessment,
    StandardDaily,
)
from app.schemas.enums import DataState, ErrorCode, PriorityLevel, QualityGrade, QualityLevel
from app.services import dingtalk_service
from app.services.coach_service import _report_payload, analyze_daily, build_today_plan
from app.services.dingtalk_service import build_daily_markdown, push_daily_report
from app.services.report_service import generate_daily
from tests.conftest import make_settings
from tests.test_migrations import _alembic_config, _table_names

REPO_ROOT = Path(__file__).resolve().parents[2]
D_DING = dt.date(2026, 10, 26)
D_PRIV = dt.date(2026, 10, 14)
NEW_BASE = "http://hs.qingtianjian.com:18080"


def _read(rel: str) -> str:
    path = REPO_ROOT / rel
    assert path.exists(), f"文件不存在: {path}"
    return path.read_text(encoding="utf-8")


def _code_lines(rel: str, *, skip_echo: bool = False) -> list[str]:
    out = []
    for ln in _read(rel).splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or (skip_echo and s.startswith("echo")):
            continue
        out.append(ln)
    return out


def _plain_settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


# ============================================================
# 1. 部署配置、CI 门禁、Lock 覆盖与 Nginx 上下文
# ============================================================
@pytest.mark.parametrize(
    ("rel", "must_have", "must_not_have", "code_only"),
    [
        ("deploy/Dockerfile.single", ("COPY frontend/dist", "nginx -t",
         "deploy/nginx.http.single.conf /etc/nginx/hs-http.conf"),
         ("COPY secrets/", "npm install", "npm ci", "npm run build"), True),
        ("docker-compose.single.yml", ("ghcr.io/", "./secrets:/app/secrets",
         "./secrets:/app/secrets:ro", "${HS_TAG:?"), ("${HS_TAG:-latest}",), False),
        ("deploy/nas_deploy_single.sh", ('TAG="${HS_TAG:?', "逐秒心率", "fit_jsonl", "自动补齐",
         "up -d"), ('TAG="${HS_TAG:-latest}"', "app.services.fit_backfill", "5.1 触发",
         "请把本机", "cp -r", "cp -a", "rsync", "scp "), True),
        ("deploy/setup_nas_proxy.sh", ("PROXY_USER", "PROXY_PASS"), (), False),
        ("scripts/pack_data.sh", ("nas_deploy_single.sh",),
         ("docker-compose.nas.yml", "nas_deploy.sh", "18000"), False),
        (".github/workflows/build-and-push.yml", ("\n  quality:", "ruff check", "pytest",
         "npx vite build", "fe-dist", "upload-artifact", "download-artifact",
         "path: frontend/dist"), (), False),
        (".github/workflows/build-and-push.yml", ("npm ci",), ("npm install --no-save",), True),
        (".gitignore", ("*.timestamp-*.mjs",), (), False),
        ("README.md", ("禁止将 18080 直接暴露到公网", "不会更新这个脚本",
         "发版必做：同步宿主部署脚本", "deploy/nas_deploy_single.sh"), (), False),
        ("deploy/nginx.http.single.conf",
         ("$hs_request_id", "map $http_x_request_id $hs_request_id"), (), False),
        ("deploy/nginx.single.conf", ("include /etc/nginx/hs-http.conf;",), (), False),
        ("backend/app/services/fit_backfill.py",
         ("def main()", '__name__ == "__main__"'), (), False),
    ],
)
def test_deploy_text_contracts(rel, must_have, must_not_have, code_only) -> None:
    text = "\n".join(_code_lines(rel)) if code_only else _read(rel)
    for token in must_have:
        assert token in text, f"{rel} 缺少 {token!r}"
    for token in must_not_have:
        assert token not in text, f"{rel} 不应包含 {token!r}"


@pytest.mark.parametrize(
    ("rel", "first", "second", "code_only"),
    [
        ("deploy/setup_nas_proxy.sh", "curl", "systemctl daemon-reload", False),
        (".github/workflows/build-and-push.yml", "npm run gen:api", "npx tsc --noEmit", False),
        ("deploy/nas_deploy_single.sh", "fit_jsonl", "up -d", True),
    ],
)
def test_deploy_ordering_contracts(rel: str, first: str, second: str, code_only: bool) -> None:
    text = "\n".join(_code_lines(rel)) if code_only else _read(rel)
    a, b = text.find(first), text.find(second)
    assert a != -1 and b != -1 and a < b, f"{rel}: {first!r} 必须在 {second!r} 之前"


def test_deploy_misc_structural_contracts() -> None:
    # .dockerignore 排除 secrets
    ignore_lines = [ln.strip() for ln in _read(".dockerignore").splitlines()]
    assert "secrets/" in ignore_lines or "secrets" in ignore_lines

    # nas_deploy_single.sh: 用 docker pull、不用 docker load、无 TAR=
    script_lines = _code_lines("deploy/nas_deploy_single.sh", skip_echo=True)
    assert all(not ("docker" in ln and "load" in ln) for ln in script_lines)
    assert all("TAR=" not in ln for ln in script_lines)
    assert any(
        ("docker" in ln.lower() or "DOCKER" in ln) and "pull" in ln
        for ln in _code_lines("deploy/nas_deploy_single.sh")
    )

    # CI build-and-push 依赖 quality
    wf = _read(".github/workflows/build-and-push.yml")
    assert "needs: quality" in wf or "needs: [quality]" in wf

    # 旧三容器独立镜像资产保持删除
    for rel in ("frontend/nginx.conf", "frontend/Dockerfile", "frontend/.dockerignore",
                "backend/Dockerfile"):
        assert not (REPO_ROOT / rel).exists(), f"{rel} 不得复活"
    assert list((REPO_ROOT / "frontend").glob("Dockerfile*")) == []
    for compose in REPO_ROOT.glob("docker-compose*.yml"):
        txt = compose.read_text(encoding="utf-8")
        assert "frontend/Dockerfile" not in txt and "context: ./frontend" not in txt

    # vite 临时文件未入 git 索引
    tracked = subprocess.run(
        ["git", "ls-files", "frontend/vite.config.ts.timestamp-*.mjs"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    assert tracked == []


@pytest.mark.parametrize(
    ("main_pkg", "plat_pkg"),
    [
        ("esbuild", "@esbuild/linux-x64"),
        ("rollup", "@rollup/rollup-linux-x64-gnu"),
    ],
)
def test_lock_contains_linux_x64_optional_binary(main_pkg: str, plat_pkg: str) -> None:
    pkgs = json.loads(_read("frontend/package-lock.json")).get("packages", {})
    entry = pkgs.get(f"node_modules/{plat_pkg}")
    assert entry is not None
    assert entry.get("os") == ["linux"]
    assert entry.get("cpu") == ["x64"]
    assert entry.get("optional") is True
    assert entry["version"] == pkgs[f"node_modules/{main_pkg}"]["version"]


def _inside_nginx_server(text: str) -> str:
    code = "\n".join(c for ln in text.splitlines() if (c := ln.split("#", 1)[0].strip()))
    parts: list[str] = []
    i, n = 0, len(code)
    while i < n:
        if code.startswith("server", i):
            j = i + 6
            while j < n and code[j] in " \t\r\n":
                j += 1
            if j < n and code[j] == "{":
                depth, k = 0, j
                while k < n:
                    depth += (code[k] == "{") - (code[k] == "}")
                    if depth == 0:
                        break
                    k += 1
                parts.append(code[j + 1 : k])
                i = k + 1
                continue
        i += 1
    return "\n".join(parts)


def test_nginx_http_context_and_detector_self_check() -> None:
    broken = (
        "map $http_x_request_id $hs_request_id { default $http_x_request_id; }\n"
        "server { listen 80; log_format hs '$remote_addr $status'; }\n"
    )
    assert "log_format hs" in _inside_nginx_server(broken)

    http_only = ("map", "log_format", "upstream", "geo", "split_clients")
    for fname in ("deploy/nginx.single.conf", "deploy/nginx.http.single.conf"):
        inside = _inside_nginx_server(_read(fname))
        for directive in http_only:
            assert all(
                not ln.strip().startswith(directive + " ") for ln in inside.splitlines()
            ), f"{fname} 将 {directive!r} 写在了 server 块内"


# ============================================================
# 2. Request ID 中间件与链路契约
# ============================================================
def _http_scope(
    *, path: str = "/api/probe", headers: list[tuple[bytes, bytes]] | None = None
) -> dict:
    return {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": headers or [], "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 80), "state": {},
    }


def _attach_capture(logger: logging.Logger, level: int = logging.DEBUG) -> io.StringIO:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(ContextFilter())
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(level)
    return stream


def _drive_mw(
    app: object, *, inbound: str | None = None, slow_ms: int | None = None
) -> tuple[list[dict], str]:
    from app.middleware import request_id as mod

    stream = _attach_capture(mod.logger)
    hdrs = [(REQUEST_ID_HEADER.lower().encode(), inbound.encode())] if inbound is not None else []
    msgs: list[dict] = []

    async def recv() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m: dict) -> None:
        msgs.append(m)

    mw = RequestIdMiddleware(app) if slow_ms is None else RequestIdMiddleware(app, slow_ms=slow_ms)
    asyncio.run(mw(_http_scope(headers=hdrs), recv, send))
    return msgs, stream.getvalue()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("abc123", "abc123"), ("a1b2c3d4e5f6", "a1b2c3d4e5f6"),
        ("req-2026.11.07", "req-2026.11.07"), ("A_b:C-d", "A_b:C-d"),
        ("a" * 128, "a" * 128), (None, None), ("", None), ("a" * 129, None),
        ("has space", None), ("semi;colon", None), ("quote'd", None),
        ("中文ID", None), ("line\nbreak", None), ("tab\there", None),
    ],
)
def test_normalize_request_id(raw: str | None, expected: str | None) -> None:
    assert normalize_request_id(raw) == expected


def test_request_id_middleware_header_and_passthrough() -> None:
    key = REQUEST_ID_HEADER.lower().encode()

    # 入站合法 ID 回写且落日志
    app_err = FastAPI()

    @app_err.get("/api/probe")
    async def _err() -> dict:
        raise HTTPException(status_code=400)

    msgs, log_out = _drive_mw(app_err, inbound="trace-abc-123")
    hmap = {k.lower(): v for k, v in msgs[0]["headers"]}
    assert msgs[0]["type"] == "http.response.start" and hmap[key] == b"trace-abc-123"
    assert "trace-abc-123" in log_out

    # 缺失/非法入站头 → 重新生成合法值
    for inbound in (None, "bad value;with junk"):
        msgs, _ = _drive_mw(FastAPI(), inbound=inbound)
        echoed = dict(msgs[0]["headers"])[key].decode()
        assert echoed and echoed != inbound and normalize_request_id(echoed) == echoed

    # 下游重复头去重为 1 且以中间件为准
    async def downstream(_scope, _recv, send) -> None:
        await send({
            "type": "http.response.start", "status": 200,
            "headers": [(b"content-type", b"application/json"), (key, b"downstream")],
        })
        await send({"type": "http.response.body", "body": b"{}"})

    msgs, _ = _drive_mw(downstream)
    hdrs = msgs[0]["headers"]
    ids = [v for k, v in hdrs if k == key]
    assert len(ids) == 1 and ids[0] != b"downstream"
    assert (b"content-type", b"application/json") in hdrs

    # 非 HTTP scope 直通
    seen: list[str] = []

    async def lifespan_app(scope, _r, _s) -> None:
        seen.append(scope["type"])

    asyncio.run(RequestIdMiddleware(lifespan_app)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]
    assert 100 <= SLOW_MS <= 5000


def test_request_id_access_log_noise_and_real_app() -> None:
    fast = FastAPI()

    @fast.get("/api/probe")
    async def _ok() -> dict:
        return {"ok": True}

    _, out_fast = _drive_mw(fast)
    assert out_fast == ""

    err = FastAPI()

    @err.get("/api/probe")
    async def _teapot() -> dict:
        raise HTTPException(status_code=418, detail="teapot")

    _, out_err = _drive_mw(err)
    assert "418" in out_err and "/api/probe" in out_err

    slow = FastAPI()

    @slow.get("/api/probe")
    async def _slow() -> dict:
        await asyncio.sleep(0.05)
        return {"ok": True}

    _, out_slow = _drive_mw(slow, slow_ms=1)
    assert "ms" in out_slow and "/api/probe" in out_slow

    from app.main import app as real_app

    with TestClient(real_app) as client:
        assert client.get("/api/health").headers.get(REQUEST_ID_HEADER)
        r_echo = client.get("/api/health", headers={REQUEST_ID_HEADER: "from-frontend-1"})
        assert r_echo.headers.get(REQUEST_ID_HEADER) == "from-frontend-1"
        r404 = client.get("/api/definitely-not-a-route")
        assert r404.status_code == 404 and r404.headers.get(REQUEST_ID_HEADER)


# ============================================================
# 3. 钉钉推送与 APP_BASE_URL
# ============================================================
def _sample_report(day: dt.date = D_DING) -> DailyReport:
    return DailyReport(
        date=day,
        quality=DataQualityReport(date=day, level=QualityLevel.ADJUSTMENT, grade=QualityGrade.OK),
        risk=RiskAssessment(
            date=day, priority=PriorityLevel.REDUCE, data_state=DataState.FULL,
            rule_version="0.3.0", decided_at=dt.datetime(2026, 10, 26, 7, 30),
        ),
        acwr=AcwrSnapshot(date=day, atl_7d=20.0, ctl_42d=18.0, acwr_42d=1.09, sufficient=True),
        recovery={"resting_heart_rate": 51, "hrv_last_night_avg": 60, "body_battery_morning": 66},
        sleep={"duration_sec": int(7.8 * 3600)},
        limitations=["ACWR 仅供参考"],
    )


def _seed_ding(session, day: dt.date = D_DING, *, plan: str | None = "Z2 有氧 40min") -> None:
    session.add(
        DailyReportRow(date=day, payload=_sample_report(day).model_dump(mode="json"), version=1)
    )
    if plan is not None:
        session.add(
            TrainingSessionRow(
                id=f"session-{day.isoformat()}", date=day, sport="running",
                name=plan, payload={}, status="draft",
            )
        )
    session.commit()


def test_dingtalk_signing_and_client_transport() -> None:
    secret, ts = "SECtest", 1_600_000_000_000
    expected = urllib.parse.quote_plus(
        base64.b64encode(hmac.new(secret.encode(), f"{ts}\n{secret}".encode(),
                                  hashlib.sha256).digest())
    )
    assert sign_dingtalk(secret, ts) == expected

    base = "https://oapi.dingtalk.com/robot/send?access_token=abc"
    url = signed_url(base, "SECx", ts)
    assert "access_token=abc" in url and f"timestamp={ts}" in url and "sign=" in url
    assert signed_url(base, "") == base

    # 正常发送
    captured: dict = {}

    def ok_handler(req: httpx.Request) -> httpx.Response:
        captured["url"], captured["body"] = str(req.url), json.loads(req.content)
        return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})

    res = DingTalkClient(
        _plain_settings(dingtalk_webhook=base),
        client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
    ).send_markdown("标题", "正文")
    assert res["errcode"] == 0 and captured["body"]["msgtype"] == "markdown"
    assert captured["body"]["markdown"] == {"title": "标题", "text": "正文"}
    assert "access_token=abc" in captured["url"]

    # errcode != 0 / 未配置
    err_client = httpx.Client(transport=httpx.MockTransport(
        lambda _r: httpx.Response(200, json={"errcode": 310000, "errmsg": "sign not match"})
    ))
    with pytest.raises(RuntimeError, match="钉钉返回错误"):
        DingTalkClient(_plain_settings(dingtalk_webhook=base), client=err_client).send_markdown(
            "t", "x"
        )
    with pytest.raises(RuntimeError, match="未配置"):
        DingTalkClient(_plain_settings()).send_markdown("t", "x")


def test_dingtalk_markdown_and_app_base_url(monkeypatch) -> None:
    title, text = build_daily_markdown(
        _sample_report(), plan_name="Z2 有氧 40min", base_url="http://base"
    )
    assert "2026-10-26" in title and "P2" in text and "ok" in text and "ACWR：1.09" in text
    assert all(tok in text for tok in ("51 bpm", "60 ms", "7.8h", "66", "今日安排：Z2 有氧 40min"))
    assert "http://base/reports/daily?date=2026-10-26" in text

    rep_no_acwr = _sample_report().model_copy(update={"acwr": None})
    _, text2 = build_daily_markdown(rep_no_acwr, plan_name=None, base_url="")
    assert "ACWR：不可计算" in text2 and "今日安排：无计划 / 休息" in text2
    assert "http://" not in text2

    # APP_BASE_URL 默认脱敏占位地址 + .env.example 锁定（禁止硬编码个人域名或旧内网 IP）
    monkeypatch.delenv("APP_BASE_URL", raising=False)
    default_s = _plain_settings()
    assert default_s.app_base_url == "http://localhost:18080"
    assert "192.168.2.10" not in default_s.app_base_url
    assert "APP_BASE_URL=http://localhost:18080" in _read(".env.example")
    _, link_text = build_daily_markdown(
        _sample_report(), plan_name=None, base_url=default_s.app_base_url
    )
    assert "[查看完整报告](http://localhost:18080/reports/daily?date=2026-10-26)" in link_text
    assert "192.168.2.10" not in link_text


def test_dingtalk_push_service_api_and_scheduler(db_session, tmp_path, monkeypatch) -> None:
    s = make_settings(
        tmp_path,
        dingtalk_webhook="https://oapi.dingtalk.com/robot/send?access_token=abc",
        app_base_url="http://base",
    )
    # 缺失日报 → 404
    with pytest.raises(AppError) as ei:
        push_daily_report(db_session, D_DING, s)
    assert ei.value.code == ErrorCode.NOT_FOUND

    _seed_ding(db_session)
    # 未配置跳过
    assert push_daily_report(db_session, D_DING, _plain_settings()) == {
        "ok": False, "skipped": True, "error": "未配置 DINGTALK_WEBHOOK"
    }

    # 成功推送 + 审计
    monkeypatch.setattr(DingTalkClient, "send_markdown", lambda self, t, x: {"errcode": 0})
    assert push_daily_report(db_session, D_DING, s)["ok"] is True
    rows = db_session.exec(
        select(AuditEventRow).where(AuditEventRow.ref == f"dingtalk:{D_DING.isoformat()}")
    ).all()
    assert rows

    # 推送失败不抛 + 审计 ok=False
    def boom(self, t, x):
        raise RuntimeError("network down")

    monkeypatch.setattr(DingTalkClient, "send_markdown", boom)
    out = push_daily_report(db_session, D_DING, s)
    assert out["ok"] is False and "network down" in out["error"]
    rows = db_session.exec(
        select(AuditEventRow).where(AuditEventRow.ref == f"dingtalk:{D_DING.isoformat()}")
    ).all()
    assert rows and rows[-1].detail["ok"] is False

    # API 端点
    monkeypatch.setattr(api_reports, "get_settings", lambda: _plain_settings(dingtalk_webhook="x"))
    assert api_reports.daily_push_enabled() == {"enabled": True}
    called: dict = {}
    monkeypatch.setattr(
        dingtalk_service, "push_daily_report",
        lambda sess, day, cfg: called.setdefault("day", day) and {"ok": True},
    )
    assert api_reports.daily_push(day=D_DING, session=db_session) == {"ok": True}
    assert called["day"] == D_DING
    monkeypatch.setattr(api_reports, "get_settings", lambda: _plain_settings())
    assert api_reports.daily_push_enabled() == {"enabled": False}

    # 调度器自动推送
    from app.orchestrator import scheduler

    monkeypatch.setattr(scheduler, "get_settings", lambda: _plain_settings(dingtalk_webhook="x"))
    monkeypatch.setattr(scheduler, "session_scope", lambda: contextlib.nullcontext(object()))
    monkeypatch.setattr(
        scheduler, "_sync_daily",
        lambda *a, **k: type("_S", (), {"status": "success", "errors": {}})(),
    )
    monkeypatch.setattr(
        scheduler, "_get_standard",
        lambda _s, d: StandardDaily(
            date=d,
            sleep_start_ts=dt.datetime.combine(d, dt.time(0, 30)),
            sleep_end_ts=dt.datetime.combine(d, dt.time(7, 0)),
        ),
    )
    monkeypatch.setattr(
        scheduler, "generate_report", lambda *a, **k: type("_R", (), {"risk": None})()
    )
    monkeypatch.setattr(scheduler, "analyze_daily", lambda *a, **k: {"summary": "ok"})
    monkeypatch.setattr(scheduler, "build_today_plan", lambda *a, **k: None)
    pushed: dict = {}
    monkeypatch.setattr(
        scheduler, "push_daily_report",
        lambda _s, d, _st: pushed.setdefault("day", d) or {"ok": True},
    )
    res = scheduler.run_daily_job(D_DING)
    assert res["steps"]["plan"] == "not_generated" and pushed["day"] == D_DING


# ============================================================
# 4. 和风天气适配器（Ed25519 JWT / 缓存 / v1 响应 / 降级）
# ============================================================
def _weather_settings(tmp_path: Path, **kw) -> Settings:
    pem = Ed25519PrivateKey.generate().private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key_path = tmp_path / "qweather_ed25519_private.pem"
    key_path.write_bytes(pem)
    return _plain_settings(
        qweather_private_key_path=key_path,
        qweather_jwt_kid="KHPN5E55QA", qweather_jwt_iss="Q17D5568C6",
        qweather_jwt_sub="4KTHBX5GGE", qweather_jwt_ttl_sec=900, **kw,
    )


def _decode_jwt_part(seg: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))


def _fake_urlopen(payload: bytes):
    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return payload

    return lambda *a, **kw: _Resp()


def test_weather_jwt_structure_signature_and_cache(tmp_path: Path, monkeypatch) -> None:
    s = _weather_settings(tmp_path)
    adapter = WeatherAdapter(s)
    token = adapter.build_jwt()
    hdr_b64, pay_b64, sig_b64 = token.split(".")
    hdr, pay = _decode_jwt_part(hdr_b64), _decode_jwt_part(pay_b64)
    assert hdr == {"alg": "EdDSA", "kid": "KHPN5E55QA"}
    assert not ({"typ", "aud", "nbf"} & set(hdr))
    now = int(time.time())
    assert pay["iss"] == "Q17D5568C6" and pay["sub"] == "4KTHBX5GGE"
    assert pay["iat"] <= now < pay["exp"]

    sig = base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4))
    assert len(sig) == 64
    priv = load_pem_private_key(s.qweather_private_key_path.read_bytes(), password=None)
    priv.public_key().verify(sig, token.rsplit(".", 1)[0].encode())

    # 缺私钥报错
    with pytest.raises(FileNotFoundError):
        WeatherAdapter(_plain_settings(qweather_private_key_path=tmp_path / "nope.pem")).build_jwt()

    # token 缓存只签一次
    calls = {"n": 0}
    orig = adapter.build_jwt
    monkeypatch.setattr(adapter, "build_jwt", lambda: (calls.__setitem__("n", calls["n"] + 1),
                                                       orig())[1])
    assert adapter._auth_token() == adapter._auth_token() and calls["n"] == 1


def test_weather_lookup_and_location_resolution(tmp_path: Path, monkeypatch) -> None:
    body = json.dumps({
        "code": "200",
        "location": [
            {"id": "1", "name": "安庆市", "lat": "30.5", "lon": "117.0"},
            {"id": "101220601", "name": "宜秀区", "lat": "30.51", "lon": "117.03",
             "adm1": "安徽省", "adm2": "安庆市"},
        ],
    }).encode()
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen(body))
    adapter = WeatherAdapter(_weather_settings(tmp_path))
    locs = adapter.lookup_city("安徽省安庆市宜秀区", adm="安庆")
    assert len(locs) == 2 and locs[1].name == "宜秀区" and locs[1].lon == "117.03"
    loc = adapter.resolve_training_location("安徽省安庆市宜秀区")
    assert loc is not None and loc.name == "宜秀区"

    # 配置已缓存坐标时不走网络
    cached = WeatherAdapter(_weather_settings(
        tmp_path, qweather_location_id="101220601", qweather_lat="30.51", qweather_lon="117.03"
    ))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("不应发起网络请求")
    ))
    assert cached.resolve_training_location().location_id == "101220601"

    # 401 返回空列表不编造
    def _raise_401(*a, **k):
        raise urllib.error.HTTPError("url", 401, "Unauthorized", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr("urllib.request.urlopen", _raise_401)
    assert adapter.lookup_city("x") == []


@pytest.mark.parametrize(
    ("method", "response", "expect_ok", "expect_status", "err_tokens"),
    [
        ("current", {"metadata": {"tag": "abc"}, "condition": {"text": "雾", "code": "501"},
                     "temperature": {"value": 21.25, "unit": "°C"}, "humidity": 0.91},
         True, None, ()),
        ("daily", {"metadata": {"tag": "def"},
                   "days": [{"forecastStartTime": "2026-10-15T16:00Z",
                             "temperatureMax": {"value": 24.14}}]},
         True, None, ()),
        ("current", {"error": {"status": 401, "title": "Unauthorized",
                               "detail": "Authentication failed"}},
         False, None, ("401", "Authentication failed")),
        ("current", {"code": "401", "location": []}, False, None, ()),
        ("current", urllib.error.URLError("boom"), False, None, ("",)),
        ("current", urllib.error.HTTPError("url", 500, "Server Error", {}, None),  # type: ignore[arg-type]
         False, 500, ()),
    ],
)
def test_weather_v1_and_error_degradation(
    tmp_path: Path, monkeypatch, method, response, expect_ok, expect_status, err_tokens
) -> None:
    if isinstance(response, Exception):
        def _boom(*a, **k):
            raise response

        monkeypatch.setattr("urllib.request.urlopen", _boom)
    else:
        monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen(json.dumps(response).encode()))
    res = getattr(WeatherAdapter(_weather_settings(tmp_path)), method)("30.51", "117.03")
    assert res.available is expect_ok
    if expect_ok and method == "current":
        assert res.code == "200" and res.data["temperature"]["value"] == 21.25
    if expect_ok and method == "daily":
        assert len(res.data["days"]) == 1
    if expect_status is not None:
        assert res.http_status == expect_status
    for tok in err_tokens:
        assert res.error and tok in res.error


# ============================================================
# 5. LLM JSON 解析与 P1 模板拦截
# ============================================================
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('前言 {"a": 1} 后记', {"a": 1}),
        ("not json at all", None),
        ("[1,2,3]", None),
    ],
)
def test_llm_parse_json(raw: str, expected: dict | None) -> None:
    assert _parse_json(raw) == expected


def test_build_plan_p1_uses_template_without_llm(db_session) -> None:
    quality = grade(D_PRIV, QualityLevel.ADJUSTMENT, {"resting_heart_rate"})
    risk = evaluate(RiskInput(on_date=D_PRIV, acwr_ratio=1.6, hrv_status="LOW"))
    assert risk.priority is PriorityLevel.REST
    rep = DailyReport(date=D_PRIV, quality=quality, risk=risk, version=1)
    db_session.add(DailyReportRow(date=D_PRIV, payload=rep.model_dump(mode="json"), version=1))
    db_session.commit()
    ts = build_today_plan(db_session, D_PRIV, Settings(llm_api_key=None))
    assert ts is not None and ts.upload_allowed is False and 15 <= ts.duration_min <= 20


# ============================================================
# 6. 日志基础设施与任务接线
# ============================================================
def test_logging_conf_contract() -> None:
    setup_logging("INFO", force=True)
    first = len(logging.getLogger().handlers)
    setup_logging("INFO", force=True)
    assert len(logging.getLogger().handlers) == first == 1

    setup_logging("warning", force=True)
    assert logging.getLogger().level == logging.WARNING
    setup_logging("INFO", force=True)

    stream = _attach_capture(logging.getLogger("hs.test.logging"), logging.INFO)
    logger = logging.getLogger("hs.test.logging")

    logger.info("无上下文")
    assert "无上下文" in stream.getvalue() and "[" in stream.getvalue()

    with log_context(task_id="job-42", date=dt.date(2026, 11, 7)):
        logger.info("日报生成完成")
    out = stream.getvalue()
    assert "job-42" in out and "2026-11-07" in out and "日报生成完成" in out

    stream.truncate(0)
    stream.seek(0)
    with log_context(task_id="outer"):
        with log_context(task_id="inner"):
            logger.info("内层")
        logger.info("外层")
    logger.info("块外")
    nested = stream.getvalue()
    assert "inner" in nested and "outer" in nested and "outer" not in nested.splitlines()[-1]

    assert LOGGER_NAMESPACES and len(LOGGER_NAMESPACES) == len(set(LOGGER_NAMESPACES))
    assert all(ns == "hs" or ns.startswith("hs.") for ns in LOGGER_NAMESPACES)

    watcher = logging.getLogger("hs.test.survives_fileconfig")
    watcher.disabled = False
    ini = REPO_ROOT / "backend" / "alembic.ini"
    try:
        logging.config.fileConfig(ini, disable_existing_loggers=False)
        assert watcher.disabled is False
    finally:
        watcher.disabled = False
        setup_logging("INFO", force=True)


@pytest.fixture()
def task_log() -> Iterator[list[str]]:
    for name in ("hs", *LOGGER_NAMESPACES):
        assert not logging.getLogger(name).disabled, f"{name} 被前序测试置 disabled"
    assert logging.root.manager.disable == logging.NOTSET
    lines: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(self.format(record))

    handler = _ListHandler()
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(ContextFilter())
    root = logging.getLogger()
    prev = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield lines
    finally:
        root.removeHandler(handler)
        root.setLevel(prev)


def test_scheduler_job_logs_carry_task_id_and_date(task_log, monkeypatch) -> None:
    import app.db.session as db_session_mod
    import app.orchestrator.scheduler as sched

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(db_session_mod, "engine", eng)
    monkeypatch.setattr(db_session_mod, "init_db", lambda: None)

    fake_sync = type("_S", (), {"status": "ok", "errors": [], "written": 0, "skipped": 0,
                                "missing": 0})()
    monkeypatch.setattr(sched, "sync_daily", lambda *a, **k: fake_sync)
    monkeypatch.setattr(sched, "get_standard", lambda *a, **k: None)
    monkeypatch.setattr(sched, "generate_report", lambda *a, **k: type("_R", (), {"risk": None})())
    monkeypatch.setattr(sched, "analyze_daily", lambda *a, **k: {"summary": "ok"})
    monkeypatch.setattr(sched, "build_today_plan", lambda *a, **k: None)
    monkeypatch.setattr(sched, "push_daily_report", lambda *a, **k: "skipped")

    sched.run_daily_job(dt.date(2026, 11, 7), now=dt.datetime(2026, 11, 7, 12, 30))
    assert "daily@2026-11-07" in "\n".join(task_log)

    def _boom(*a, **k):
        raise RuntimeError("同步炸了")

    monkeypatch.setattr(sched, "run_local_evening_sync", _boom)
    sched.run_local_evening_sync_job()
    joined = "\n".join(task_log)
    assert f"local_evening_sync@{dt.date.today().isoformat()}" in joined and "同步炸了" in joined


# ============================================================
# 7. 隐私与外发审计（REQ-PRIV-001/002）
# ============================================================
ALLOWED_KEYS = {
    "date", "priority", "data_state", "risk_rules", "missing_inputs",
    "data_quality", "quality_missing", "resting_heart_rate", "hrv_last_night_avg",
    "body_battery_morning", "sleep_score", "sleep_duration_sec", "acwr",
    "load_combined", "limitations", "lifestyle",
    "sse_summary", "deterministic_nutrition", "knowledge_refs",
}
FORBIDDEN_TOKENS = (
    "heartRateValues", "bodyBatteryValues", "spO2Values", "stressValues",
    "respirationValues", "sleepLevels", "sleepMovement", "sleepStartTimestampGMT",
    "activityId", "rawData",
)


def test_privacy_outbound_whitelist_and_audit(db_session, test_settings, monkeypatch) -> None:
    assert DEFAULT_SCOPE == "aggregated_daily_metrics"
    with pytest.raises(AppError) as ei:
        analyze_daily(db_session, D_PRIV, test_settings)
    assert ei.value.code == ErrorCode.NOT_FOUND

    report = generate_daily(db_session, D_PRIV, test_settings)
    assert set(_report_payload(report)) <= ALLOWED_KEYS

    captured: dict = {}

    def fake_chat_json(self, messages, **_kw):
        captured["messages"] = messages
        return {"summary": "s", "over_under": "o", "suggestions": [], "cautions": []}

    monkeypatch.setattr(LlmAdapter, "chat_json", fake_chat_json)
    analyze_daily(db_session, D_PRIV, test_settings)

    content = captured["messages"][1]["content"]
    sent = json.loads(content[content.index("{") : content.rindex("}") + 1])
    assert set(sent) <= ALLOWED_KEYS
    for tok in FORBIDDEN_TOKENS:
        assert tok not in content

    rows = db_session.exec(
        select(AuditEventRow).where(AuditEventRow.category == "modelChange")
    ).all()
    events = [r for r in rows if r.detail.get("purpose") == "daily_analysis"]
    assert events
    detail = events[-1].detail
    assert detail["scope"] == DEFAULT_SCOPE and detail["model"] and detail["result"] == "ok"

    archives = list(test_settings.audit_dir.glob("*.jsonl"))
    assert archives
    text = "".join(p.read_text(encoding="utf-8") for p in archives)
    assert "daily_analysis" in text and DEFAULT_SCOPE in text


# ============================================================
# 8. G-17 data_quality 死表/死路由清理 & 运维健康检查
# ============================================================
def test_data_quality_table_and_route_removed(tmp_path: Path, monkeypatch) -> None:
    """基线迁移不含 data_quality 表、模型无 DataQualityRow、OpenAPI 无 /api/data/quality。"""
    from app.db import models as db_models
    from app.main import app as real_app

    db = tmp_path / "g17.db"
    cfg = _alembic_config(db, monkeypatch)
    command.upgrade(cfg, "head")
    assert "data_quality" not in _table_names(db)
    command.downgrade(cfg, "base")
    assert "data_quality" not in _table_names(db)
    assert not hasattr(db_models, "DataQualityRow")
    assert "/api/data/quality" not in real_app.openapi()["paths"]


@pytest.mark.parametrize(
    ("secret", "expected"),
    [(None, False), (SecretStr(""), False), (SecretStr("   "), False), (SecretStr("sk-abc"), True)],
)
def test_secret_present_and_settings_ready(secret, expected) -> None:
    assert Settings._secret_present(secret) is expected
    assert _plain_settings(llm_api_key=secret).llm_ready is expected
    assert _plain_settings(garmin_email=None).garmin_email is None


def test_ops_health_consistency_and_no_dev_paths(db_session, monkeypatch, tmp_path: Path) -> None:
    # 源码不得含开发机硬编码路径
    src = inspect.getsource(ops_api.health)
    for forbidden in ("AppData", "dsh-plugin", "WorkBuddy AI", "F:/", "F:\\\\"):
        assert forbidden not in src

    # LLM 未配置 vs 已配置
    monkeypatch.setattr(ops_api, "get_settings", lambda: _plain_settings(llm_api_key=SecretStr("")))
    llm = next(d for d in ops_api.health(db_session).deps if d.name == "llm")
    assert llm.ok is False and llm.detail == "not configured"

    monkeypatch.setattr(
        ops_api, "get_settings",
        lambda: _plain_settings(
            llm_api_key=SecretStr("sk-x"), llm_provider="deepseek", llm_model_daily="deepseek-chat"
        ),
    )
    llm2 = next(d for d in ops_api.health(db_session).deps if d.name == "llm")
    assert llm2.ok is True and llm2.detail == "deepseek / deepseek-chat"

    # Garmin 仅由 Settings 决定，且不再有 tredict 依赖项
    tokenstore = tmp_path / "garmin_tokens"
    tokenstore.mkdir()
    (tokenstore / "tokens.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        ops_api, "get_settings", lambda: _plain_settings(garmin_tokenstore=tokenstore)
    )
    resp = ops_api.health(db_session)
    garmin = next(d for d in resp.deps if d.name == "garmin")
    assert garmin.ok is True and garmin.detail == f"tokenstore={tokenstore / 'tokens.json'}"
    assert not any(d.name == "tredict" for d in resp.deps)

    monkeypatch.setattr(
        ops_api, "get_settings",
        lambda: _plain_settings(garmin_tokenstore=tmp_path / "absent", garmin_email=None),
    )
    garmin_off = next(d for d in ops_api.health(db_session).deps if d.name == "garmin")
    assert garmin_off.ok is False and garmin_off.detail == "not configured"


def test_analyze_daily_uses_real_body_weight_for_nutrition(
    db_session, test_settings, monkeypatch
) -> None:
    """generate_daily 写入真实体重至 recovery.weight_kg，analyze_daily 按真实体重计算营养。"""
    from app.schemas.domain import StandardDaily
    from app.storage.standard_store import upsert_standard
    from sse.nutrition import NutritionInput, build_nutrition_plan
    from sse.schemas import SportModality

    upsert_standard(
        db_session,
        StandardDaily(
            date=D_PRIV,
            resting_heart_rate=52,
            hrv_last_night_avg=60.0,
            sleep_duration_sec=26000,
            sleep_score=80,
            body_battery_morning=78,
            weight_kg=62.5,
        ),
    )
    db_session.commit()

    report = generate_daily(db_session, D_PRIV, test_settings)
    assert report.recovery.get("weight_kg") == 62.5

    captured: dict = {}

    def fake_chat_json(self, messages, **_kw):
        captured["messages"] = messages
        return {"summary": "s", "over_under": "o", "suggestions": [], "cautions": []}

    monkeypatch.setattr(LlmAdapter, "chat_json", fake_chat_json)
    analyze_daily(db_session, D_PRIV, test_settings)

    content = captured["messages"][1]["content"]
    sent = json.loads(content[content.index("{") : content.rindex("}") + 1])
    exp_62_5 = build_nutrition_plan(
        NutritionInput(body_mass_kg=62.5, modality=SportModality.RUNNING, duration_min=45.0)
    ).to_prompt_dict()
    exp_70_0 = build_nutrition_plan(
        NutritionInput(body_mass_kg=70.0, modality=SportModality.RUNNING, duration_min=45.0)
    ).to_prompt_dict()
    assert sent["deterministic_nutrition"] == exp_62_5
    assert sent["deterministic_nutrition"] != exp_70_0


def test_analyze_daily_aggregates_yesterday_activities_duration_and_handles_none_risk(
    db_session, test_settings, monkeypatch
) -> None:
    """昨日活动列表含 95 min 跑步时营养引擎拿到 95.0 min，且 report.risk=None 不抛异常。"""
    from app.db.models import DailyReportRow
    from app.schemas.domain import StandardDaily
    from app.storage.standard_store import upsert_standard
    from sse.nutrition import NutritionInput, build_nutrition_plan
    from sse.schemas import SportModality

    upsert_standard(
        db_session,
        StandardDaily(
            date=D_PRIV, resting_heart_rate=52, hrv_last_night_avg=60.0,
            sleep_duration_sec=26000, sleep_score=80, body_battery_morning=78, weight_kg=70.0,
        ),
    )
    db_session.commit()
    report = generate_daily(db_session, D_PRIV, test_settings)
    report.yesterday_training = {
        "date": (D_PRIV - dt.timedelta(days=1)).isoformat(),
        "activities": [{"sport": "running", "name": "长跑", "duration_sec": 5700}],
    }
    row = db_session.exec(select(DailyReportRow).where(DailyReportRow.date == D_PRIV)).first()
    assert row is not None
    row.payload = report.model_dump(mode="json")
    db_session.add(row)
    db_session.commit()

    captured: dict = {}

    def fake_chat_json(self, messages, **_kw):
        captured["messages"] = messages
        return {"summary": "s", "over_under": "o", "suggestions": [], "cautions": []}

    monkeypatch.setattr("app.services.coach_service.resolve_daily_risk", lambda *_a, **_kw: None)
    monkeypatch.setattr(LlmAdapter, "chat_json", fake_chat_json)
    analyze_daily(db_session, D_PRIV, test_settings)

    content = captured["messages"][1]["content"]
    sent = json.loads(content[content.index("{") : content.rindex("}") + 1])
    exp_95 = build_nutrition_plan(
        NutritionInput(body_mass_kg=70.0, modality=SportModality.RUNNING, duration_min=95.0)
    ).to_prompt_dict()
    assert sent["deterministic_nutrition"] == exp_95
