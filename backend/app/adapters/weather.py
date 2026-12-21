"""和风天气适配器：Ed25519 JWT 鉴权 + 地点解析 + 实时/逐日预报（失败降级，不编造数据）。

- 使用 ``cryptography`` 直接签 EdDSA JWT（header 仅 ``alg``/``kid``，不含 ``typ``），按 TTL 缓存。
- ``_parse`` 支持新版 v1 错误体（``{"error": {...}}``）、旧版 ``code != "200"`` 及 HTTP >= 400
  判失败，其余 2xx dict 响应视为成功。
"""

from __future__ import annotations

import base64
import contextlib
import gzip
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from app.config import Settings

logger = logging.getLogger("hs.adapters.weather")

_TOKEN_REFRESH_MARGIN_SEC = 60


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _decode_json_bytes(raw: bytes) -> object:
    with contextlib.suppress(OSError):
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8", "replace"))


@dataclass(slots=True)
class WeatherResult:
    """天气查询结果（统一可用性语义）。"""

    available: bool
    data: dict = field(default_factory=dict)
    error: str | None = None
    http_status: int | None = None

    @property
    def code(self) -> str | None:
        if self.available:
            return "200"
        err = self.data.get("error") if isinstance(self.data, dict) else None
        if isinstance(err, dict) and err.get("status") is not None:
            return str(err.get("status"))
        return None


@dataclass(slots=True)
class LocationInfo:
    """地点解析结果。"""

    location_id: str
    name: str
    lat: str
    lon: str
    adm1: str = ""
    adm2: str = ""


class WeatherAdapter:
    """和风天气适配器：JWT 认证 + 地点解析 + 实时/预报。"""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._token: str | None = None
        self._token_exp: float = 0.0

    def _private_key_path(self) -> Path:
        return self._settings.qweather_private_key_path

    def build_jwt(self) -> str:
        """按和风规范生成 EdDSA JWT（header 仅 alg/kid，无 typ）。"""
        from cryptography.hazmat.primitives.serialization import load_pem_private_key

        key_path = self._private_key_path()
        if not key_path.exists():
            raise FileNotFoundError(f"和风天气私钥不存在：{key_path}")
        try:
            private_key = load_pem_private_key(key_path.read_bytes(), password=None)
        except Exception as exc:  # noqa: BLE001 — 不回显私钥内容
            raise ValueError(f"和风天气私钥加载失败（{type(exc).__name__}）") from exc

        now = int(time.time())
        header = {"alg": "EdDSA", "kid": self._settings.qweather_jwt_kid}
        payload = {
            "iss": self._settings.qweather_jwt_iss,
            "sub": self._settings.qweather_jwt_sub,
            "iat": now - 30,
            "exp": now + self._settings.qweather_jwt_ttl_sec,
        }
        signing_input = (
            f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}"
            f".{_b64url(json.dumps(payload, separators=(',', ':')).encode())}"
        )
        return f"{signing_input}.{_b64url(private_key.sign(signing_input.encode()))}"

    def _auth_token(self) -> str:
        now = time.time()
        if self._token is None or now >= self._token_exp - _TOKEN_REFRESH_MARGIN_SEC:
            self._token = self.build_jwt()
            self._token_exp = now + self._settings.qweather_jwt_ttl_sec
            logger.info("和风天气 JWT 已刷新（ttl=%ss）", self._settings.qweather_jwt_ttl_sec)
        return self._token

    def _request(self, path: str, params: dict[str, str] | None = None) -> WeatherResult:
        """发起带 JWT 的 GET；失败返回 ``available=False``（不抛异常）。"""
        url = f"https://{self._settings.qweather_api_host}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        try:
            token = self._auth_token()
        except (FileNotFoundError, ValueError) as exc:
            logger.warning("和风天气认证准备失败：%s", exc)
            return WeatherResult(available=False, error=str(exc))

        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return self._parse(resp.read(), getattr(resp, "status", 200))
        except urllib.error.HTTPError as e:
            return WeatherResult(
                available=False,
                error=f"HTTP {e.code}（{self._auth_hint(e.code)}）",
                http_status=e.code,
                data=self._read_body(e),
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return WeatherResult(available=False, error=f"网络失败（{type(exc).__name__}）")

    @staticmethod
    def _read_body(err: urllib.error.HTTPError) -> dict:
        try:
            obj = _decode_json_bytes(err.read())
            return obj if isinstance(obj, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    @staticmethod
    def _auth_hint(status: int) -> str:
        if status == 401:
            return (
                "鉴权失败：检查公钥是否已上传控制台、凭据认证方式是否为 JWT、"
                "kid/iss/sub 是否一致"
            )
        if status == 403:
            return "无权限：检查凭据是否启用、套餐是否包含该 API"
        return "请求失败"

    def _parse(self, raw: bytes, status: int) -> WeatherResult:
        try:
            data = _decode_json_bytes(raw)
        except json.JSONDecodeError:
            return WeatherResult(available=False, error="响应非 JSON", http_status=status)
        if not isinstance(data, dict):
            return WeatherResult(available=False, error="响应结构异常", http_status=status)

        err = data.get("error")
        if isinstance(err, dict):
            raw_code = err.get("status")
            try:
                code_int = int(raw_code) if raw_code is not None else None
            except (TypeError, ValueError):
                code_int = None
            detail = err.get("detail") or err.get("title") or ""
            hint = self._auth_hint(code_int) if code_int in (401, 403) else ""
            msg = f"和风返回错误 status={raw_code}"
            if detail:
                msg += f"（{detail}）"
            if hint:
                msg += f"；{hint}"
            return WeatherResult(available=False, error=msg, http_status=status, data=data)

        if "code" in data and str(data.get("code")) != "200":
            return WeatherResult(
                available=False,
                error=f"和风返回 code={data.get('code')}",
                http_status=status,
                data=data,
            )
        if status >= 400:
            return WeatherResult(
                available=False, error=f"HTTP {status}", http_status=status, data=data
            )
        return WeatherResult(available=True, data=data, http_status=status)

    def lookup_city(
        self, location: str, *, adm: str = "", number: int = 3, range_code: str | None = "cn"
    ) -> list[LocationInfo]:
        """城市/地点解析（失败返回空列表；range_code=None 时不限国家，支持海外城市）。"""
        params: dict[str, str] = {"location": location, "number": str(number)}
        if range_code:
            params["range"] = range_code
        if adm:
            params["adm"] = adm
        res = self._request("/geo/v2/city/lookup", params)
        if not res.available:
            logger.warning("和风地点解析失败：%s", res.error)
            return []
        return [
            LocationInfo(
                location_id=str(loc.get("id", "")),
                name=str(loc.get("name", "")),
                lat=str(loc.get("lat", "")),
                lon=str(loc.get("lon", "")),
                adm1=str(loc.get("adm1", "")),
                adm2=str(loc.get("adm2", "")),
            )
            for loc in res.data.get("location", [])
        ]

    def current(self, lat: str, lon: str) -> WeatherResult:
        return self._request(f"/weather/v1/current/{lat}/{lon}")

    def daily(self, lat: str, lon: str, *, days: int = 7) -> WeatherResult:
        return self._request(f"/weather/v1/daily/{lat}/{lon}", {"days": str(days)})

    def resolve_training_location(self, location: str | None = None) -> LocationInfo | None:
        """解析训练地点（优先复用配置缓存，失败返回 None）。"""
        s = self._settings
        target = location or s.qweather_location
        if location is None and s.qweather_location_id and s.qweather_lat and s.qweather_lon:
            return LocationInfo(
                location_id=s.qweather_location_id,
                name=target,
                lat=s.qweather_lat,
                lon=s.qweather_lon,
            )
        if not target:
            return None
        candidates = self.lookup_city(target, number=3)
        if not candidates:
            candidates = self.lookup_city(target, number=3, range_code=None)
        if not candidates:
            return None
        exact = [c for c in candidates if target.endswith(c.name)]
        return exact[0] if exact else candidates[0]
