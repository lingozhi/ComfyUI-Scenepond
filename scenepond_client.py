from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlparse

import requests

DEFAULT_BASE_URL = "https://open.scenepond.ai"
IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
PLACEHOLDER_KEYS = {
    "",
    "sk-REPLACE_WITH_YOUR_SCENEPOND_API_KEY",
    "YOUR_SCENEPOND_API_KEY",
}

# Session-level SHA-256 -> (reference_uri, expires_at) cache scoped per account fingerprint.
_UPLOAD_CACHE: dict[tuple[str, str], tuple[str, int]] = {}

# Session-level base_url -> (fetched_at, {model_id: parameters_schema}) cache from GET /api/pricing.
_PRICING_SCHEMA_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_PRICING_CACHE_TTL_SEC = 600.0


class ScenepondAPIError(RuntimeError):
    """Raised when Scenepond rejects a request or a task finishes with failed status."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        task_id: str | None = None,
        retryable: bool | None = None,
        charged: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.task_id = task_id
        self.retryable = retryable
        self.charged = charged


@dataclass(frozen=True)
class ScenepondConnectionConfig:
    api_key: str
    base_url: str = DEFAULT_BASE_URL
    max_reservation: int = 0
    poll_interval_sec: float = 4.0
    timeout_sec: float = 900.0


def normalize_base_url(base_url: str | None) -> str:
    cleaned = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if not cleaned:
        cleaned = DEFAULT_BASE_URL
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid Scenepond base_url: {base_url!r}")
    return cleaned


def fetch_live_pricing_schemas(
    base_url: str = DEFAULT_BASE_URL,
    *,
    session: requests.Session | None = None,
    timeout_sec: float = 2.5,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetches public scenepond-task model schemas from GET /api/pricing with graceful offline fallback."""
    norm_url = normalize_base_url(base_url)
    now = time.monotonic()
    if not force_refresh and norm_url in _PRICING_SCHEMA_CACHE:
        cached_at, schemas = _PRICING_SCHEMA_CACHE[norm_url]
        if (now - cached_at) < _PRICING_CACHE_TTL_SEC:
            return schemas

    http = session or requests.Session()
    try:
        resp = http.get(
            f"{norm_url}/api/pricing",
            headers={"Accept": "application/json", "User-Agent": "ComfyUI-Scenepond/0.1.0"},
            timeout=timeout_sec,
        )
        if resp.status_code != 200:
            return _PRICING_SCHEMA_CACHE.get(norm_url, (0.0, {}))[1]
        body = resp.json()
        rows = body.get("data") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            return {}
        schemas: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            model_name = str(row.get("model_name") or "").strip()
            if not model_name:
                continue
            endpoints = row.get("supported_endpoint_types")
            schema = row.get("parameters_schema")
            if isinstance(endpoints, list) and "scenepond-task" not in endpoints:
                continue
            if isinstance(schema, dict):
                schemas[model_name] = schema
            elif isinstance(endpoints, list) and "scenepond-task" in endpoints:
                schemas[model_name] = {}
        _PRICING_SCHEMA_CACHE[norm_url] = (now, schemas)
        return schemas
    except Exception:
        return _PRICING_SCHEMA_CACHE.get(norm_url, (0.0, {}))[1]


def resolve_connection_config(
    *,
    config: ScenepondConnectionConfig | None = None,
    api_key: str = "",
    base_url: str = "",
    max_reservation: int = 0,
    poll_interval_sec: float = 4.0,
    timeout_sec: float = 900.0,
    config_file: Path | None = None,
) -> ScenepondConnectionConfig:
    resolved_key = api_key.strip()
    resolved_url = base_url.strip()
    resolved_max_res = max_reservation
    resolved_poll = poll_interval_sec
    resolved_timeout = timeout_sec

    if config is not None:
        if resolved_key in PLACEHOLDER_KEYS:
            resolved_key = config.api_key.strip()
        if not resolved_url:
            resolved_url = config.base_url
        if resolved_max_res <= 0:
            resolved_max_res = config.max_reservation
        if poll_interval_sec == 4.0:
            resolved_poll = config.poll_interval_sec
        if timeout_sec == 900.0:
            resolved_timeout = config.timeout_sec

    file_data: dict[str, Any] = {}
    cfg_path = config_file or (Path(__file__).resolve().parent / "scenepond_config.json")
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                file_data = loaded
        except (OSError, json.JSONDecodeError):
            file_data = {}

    if resolved_key in PLACEHOLDER_KEYS:
        env_key = os.environ.get("SCENEPOND_API_KEY", "").strip()
        if env_key not in PLACEHOLDER_KEYS:
            resolved_key = env_key
    if resolved_key in PLACEHOLDER_KEYS:
        file_key = str(file_data.get("api_key", "")).strip()
        if file_key not in PLACEHOLDER_KEYS:
            resolved_key = file_key

    if not resolved_url:
        resolved_url = (
            os.environ.get("SCENEPOND_BASE_URL", "").strip()
            or str(file_data.get("base_url", "")).strip()
            or DEFAULT_BASE_URL
        )

    if resolved_key in PLACEHOLDER_KEYS:
        raise ScenepondAPIError(
            "未配置 Scenepond API Key / Missing Scenepond API Key. "
            "请在节点中输入 api_key、连接 Scenepond API Config 节点、设置环境变量 SCENEPOND_API_KEY，"
            "或在插件目录创建 scenepond_config.json。"
        )

    return ScenepondConnectionConfig(
        api_key=resolved_key,
        base_url=normalize_base_url(resolved_url),
        max_reservation=max(0, int(resolved_max_res)),
        poll_interval_sec=max(1.0, float(resolved_poll)),
        timeout_sec=max(15.0, float(resolved_timeout)),
    )


def supports_receipt_recovery(model_id: str) -> bool:
    if model_id.startswith("bytedance/seedance-2.5/"):
        return True
    match = re.match(
        r"^scenepond-cs/(seedance-(?:2\.5(?:-flash)?|2\.0(?:-(?:fast|mini))?))/(text-to-video|image-to-video|reference-to-video)$",
        model_id,
    )
    return match is not None


def _extract_task_object(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("task_id"):
        return payload
    nested = payload.get("data")
    if isinstance(nested, dict) and nested.get("task_id"):
        return nested
    return payload


class ScenepondClient:
    """Thin, billing-safe HTTP client for Scenepond /v1/tasks, /v1/media/images, and /v1/chat/completions."""

    def __init__(
        self,
        config: ScenepondConnectionConfig,
        *,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.session = session or requests.Session()

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "User-Agent": "ComfyUI-Scenepond/0.1.0",
        }
        if extra:
            headers.update(extra)
        return headers

    def get_model_schema(self, model_id: str) -> dict[str, Any] | None:
        schemas = fetch_live_pricing_schemas(self.config.base_url, session=self.session)
        schema = schemas.get(model_id)
        return schema if isinstance(schema, dict) and schema else None

    def upload_reference_image(
        self,
        png_bytes: bytes,
        *,
        filename: str = "frame.png",
        use_cache: bool = True,
    ) -> str:
        """Uploads a local image to POST /v1/media/images and returns scenepond-input://<uuid>."""
        if not png_bytes:
            raise ValueError("Cannot upload empty image bytes")

        digest = hashlib.sha256(png_bytes).hexdigest()
        key_fingerprint = hashlib.sha256(self.config.api_key.encode("utf-8")).hexdigest()[:16]
        cache_key = (f"{self.config.base_url}:{key_fingerprint}", digest)

        now = int(time.time())
        if use_cache and cache_key in _UPLOAD_CACHE:
            cached_ref, expires_at = _UPLOAD_CACHE[cache_key]
            if expires_at == 0 or (expires_at - now) > 300:
                return cached_ref

        url = f"{self.config.base_url}/v1/media/images"
        # Scenepond strictly requires a single multipart file part named "file" with no extra fields;
        # requests generates multipart/form-data; boundary=... automatically.
        resp = self.session.post(
            url,
            headers=self._auth_headers(),
            files={"file": (filename, png_bytes, "image/png")},
            timeout=(10.0, 90.0),
        )
        payload = self._decode_json(resp)
        if resp.status_code not in (200, 201) or not payload.get("success"):
            code = payload.get("code") or (payload.get("error") or {}).get("code")
            msg = payload.get("message") or (payload.get("error") or {}).get("message") or resp.text
            raise ScenepondAPIError(
                f"上传参考图失败 / Reference image upload failed (HTTP {resp.status_code}, code={code}): {msg}",
                status_code=resp.status_code,
                code=code,
            )

        data = payload.get("data") or {}
        reference = str(data.get("reference", "")).strip()
        if not reference.startswith("scenepond-input://"):
            raise ScenepondAPIError(
                f"Unexpected /v1/media/images response without scenepond-input:// reference: {payload}"
            )
        expires_at = int(data.get("expires_at") or 0)
        if use_cache:
            _UPLOAD_CACHE[cache_key] = (reference, expires_at)
        return reference

    def submit_task(
        self,
        model_id: str,
        parameters: dict[str, Any],
        *,
        callback_url: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Submits an async task to POST /v1/tasks. Never auto-retries a timed-out POST."""
        model_clean = model_id.strip()
        if not model_clean:
            raise ValueError("model_id is required")

        headers = self._auth_headers({"Content-Type": "application/json"})
        if self.config.max_reservation > 0:
            headers["X-Scenepond-Max-Reservation"] = str(self.config.max_reservation)

        recovery_key: str | None = None
        if idempotency_key:
            if not IDEMPOTENCY_KEY_PATTERN.match(idempotency_key):
                raise ValueError("idempotency_key must be 8-128 chars of [A-Za-z0-9_-]")
            recovery_key = idempotency_key
            headers["Idempotency-Key"] = recovery_key
        elif supports_receipt_recovery(model_clean):
            recovery_key = f"sp_comfy_{uuid.uuid4().hex}"
            headers["Idempotency-Key"] = recovery_key

        # Top-level body strictly admits only model, parameters, and optional callback_url.
        body: dict[str, Any] = {
            "model": model_clean,
            "parameters": parameters,
        }
        if callback_url.strip():
            body["callback_url"] = callback_url.strip()

        url = f"{self.config.base_url}/v1/tasks"
        try:
            resp = self.session.post(
                url,
                headers=headers,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                timeout=(10.0, 45.0),
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            if recovery_key and supports_receipt_recovery(model_clean):
                recovered = self.try_recover_receipt(recovery_key)
                if recovered is not None:
                    return recovered
            recovery_hint = (
                f" Idempotency-Key={recovery_key} (可通过凭据或后台任务列表核对)"
                if recovery_key
                else ""
            )
            raise ScenepondAPIError(
                "POST /v1/tasks 网络超时，为防止重复扣费已停止自动重提。"
                f"请先在 Scenepond 控制台检查任务是否已创建。{recovery_hint} ({exc})"
            ) from exc

        raw_payload = self._decode_json(resp)
        if resp.status_code not in (200, 201, 202):
            err_obj = raw_payload.get("error") if isinstance(raw_payload.get("error"), dict) else {}
            code = err_obj.get("code") or raw_payload.get("code")
            msg = err_obj.get("message") or raw_payload.get("message") or resp.text
            retryable = err_obj.get("retryable")
            raise ScenepondAPIError(
                f"提交生成任务失败 / Task submission failed (HTTP {resp.status_code}, code={code}): {msg}",
                status_code=resp.status_code,
                code=code,
                retryable=retryable if isinstance(retryable, bool) else None,
            )

        payload = _extract_task_object(raw_payload)
        if not payload.get("task_id"):
            raise ScenepondAPIError(f"POST /v1/tasks response missing task_id: {raw_payload}")
        return payload

    def try_recover_receipt(
        self,
        idempotency_key: str,
        *,
        attempts: int = 3,
        delay_sec: float = 2.0,
    ) -> dict[str, Any] | None:
        """Queries GET /v1/tasks/receipts/{key} to safely recover a committed Seedance submission."""
        if not IDEMPOTENCY_KEY_PATTERN.match(idempotency_key):
            return None
        url = f"{self.config.base_url}/v1/tasks/receipts/{quote(idempotency_key, safe='')}"
        for attempt in range(attempts):
            try:
                resp = self.session.get(url, headers=self._auth_headers(), timeout=(10.0, 20.0))
                if resp.status_code == 200:
                    payload = _extract_task_object(self._decode_json(resp))
                    if payload.get("task_id"):
                        return payload
                elif resp.status_code != 202:
                    return None
            except requests.RequestException:
                pass
            if attempt + 1 < attempts:
                time.sleep(delay_sec)
        return None

    def get_task(self, task_id: str) -> dict[str, Any]:
        clean_id = task_id.strip()
        if not clean_id:
            raise ValueError("task_id is required")
        url = f"{self.config.base_url}/v1/tasks/{quote(clean_id, safe='')}"
        resp = self.session.get(url, headers=self._auth_headers(), timeout=(10.0, 30.0))
        raw_payload = self._decode_json(resp)
        if resp.status_code != 200:
            err_obj = raw_payload.get("error") if isinstance(raw_payload.get("error"), dict) else {}
            code = err_obj.get("code") or raw_payload.get("code")
            msg = err_obj.get("message") or raw_payload.get("message") or resp.text
            raise ScenepondAPIError(
                f"查询任务状态失败 / Failed to query task {clean_id} (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                code=code,
                task_id=clean_id,
            )
        return _extract_task_object(raw_payload)

    def wait_for_task(
        self,
        task_id: str,
        *,
        initial_task: dict[str, Any] | None = None,
        on_progress: Callable[[int, str, dict[str, Any] | None], None] | None = None,
        check_interrupt: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Polls GET /v1/tasks/{task_id} across submitting/queued/processing until succeeded or failed."""
        deadline = time.monotonic() + self.config.timeout_sec
        current = initial_task
        consecutive_transient_errors = 0
        logged_attention_code: str | None = None

        while True:
            if check_interrupt is not None:
                try:
                    check_interrupt()
                except BaseException:
                    print(
                        f"[ComfyUI-Scenepond] 本地轮询已取消。任务仍在云端运行，稍后可用 Scenepond Fetch / Resume Task 节点免费取回结果: task_id={task_id}"
                    )
                    raise

            if current is None:
                try:
                    current = self.get_task(task_id)
                    consecutive_transient_errors = 0
                except (requests.RequestException, ScenepondAPIError) as exc:
                    status_code = getattr(exc, "status_code", None)
                    is_transient = isinstance(exc, requests.RequestException) or status_code in (
                        429,
                        500,
                        502,
                        503,
                        504,
                    )
                    consecutive_transient_errors += 1
                    if not is_transient or consecutive_transient_errors > 8 or time.monotonic() >= deadline:
                        raise
                    time.sleep(min(15.0, self.config.poll_interval_sec * consecutive_transient_errors))
                    continue

            status = str(current.get("status", "")).lower()
            raw_progress = current.get("progress", 0)
            try:
                progress = int(float(str(raw_progress).rstrip("%") or 0))
            except ValueError:
                progress = 0
            attention = current.get("attention") if isinstance(current.get("attention"), dict) else None
            if attention:
                att_code = str(attention.get("code") or "")
                if att_code and att_code != logged_attention_code:
                    logged_attention_code = att_code
                    att_msg = str(attention.get("message") or "")
                    print(
                        f"[ComfyUI-Scenepond] task_id={task_id} 状态提示 ({att_code}): {att_msg} — 继续安全等待，绝不重发扣费请求。"
                    )

            if on_progress is not None:
                on_progress(max(0, min(100, progress)), status, attention)

            if status in ("succeeded", "success"):
                return current

            if status in ("failed", "failure"):
                err_obj = current.get("error") if isinstance(current.get("error"), dict) else {}
                code = err_obj.get("code") or "generation_failed"
                msg = err_obj.get("message") or current.get("fail_reason") or "Generation failed"
                retryable = err_obj.get("retryable")
                charged = err_obj.get("charged")
                charge_note = ""
                if charged is False:
                    charge_note = " [未扣费 / Not charged]"
                elif charged is True:
                    charge_note = " [已计费 / Charged]"
                raise ScenepondAPIError(
                    f"任务生成失败 / Task {task_id} failed ({code}){charge_note}: {msg}",
                    code=code,
                    task_id=task_id,
                    retryable=retryable if isinstance(retryable, bool) else None,
                    charged=charged if isinstance(charged, bool) else None,
                )

            # Non-terminal states include submitting, queued, processing
            if time.monotonic() >= deadline:
                raise ScenepondAPIError(
                    f"等待任务超时 ({self.config.timeout_sec:.0f}s, 当前状态={status})。请勿盲目重提！"
                    f"可复制 task_id={task_id} 到 Scenepond Fetch / Resume Task 节点继续免费获取结果。",
                    code="poll_timeout",
                    task_id=task_id,
                )

            current = None
            time.sleep(self.config.poll_interval_sec)

    def list_artifacts(self, task_id: str) -> list[dict[str, Any]]:
        clean_id = task_id.strip()
        url = f"{self.config.base_url}/v1/tasks/{quote(clean_id, safe='')}/artifacts"
        resp = self.session.get(url, headers=self._auth_headers(), timeout=(10.0, 30.0))
        payload = self._decode_json(resp)
        if resp.status_code != 200:
            err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            code = err_obj.get("code") or payload.get("code")
            msg = err_obj.get("message") or payload.get("message") or resp.text
            raise ScenepondAPIError(
                f"获取成品列表失败 / Failed to list artifacts for {clean_id} (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                code=code,
                task_id=clean_id,
            )
        artifacts = payload.get("artifacts")
        if not isinstance(artifacts, list) and isinstance(payload.get("data"), dict):
            artifacts = payload["data"].get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            legacy_url = payload.get("legacy_content_url")
            if isinstance(legacy_url, str) and legacy_url:
                return [{"key": "video", "type": "video", "mime_type": "video/mp4", "content_url": legacy_url}]
            raise ScenepondAPIError(
                f"任务 {clean_id} 已完成但未返回可下载成品 / No artifacts returned for {clean_id}",
                task_id=clean_id,
            )
        return artifacts

    def download_artifact(self, content_url: str, dest_path: Path) -> Path:
        """Downloads an artifact atomically.

        Signed `?access=` capability URLs are fetched without Authorization first so
        Scenepond's Media Edge 307 redirect works cleanly without cross-origin token leakage;
        same-origin unsigned URLs (or 401/403 fallback) use Bearer authentication.
        """
        raw_url = content_url.strip()
        if raw_url.startswith("/"):
            raw_url = f"{self.config.base_url}{raw_url}"

        parsed = urlparse(raw_url)
        base_parsed = urlparse(self.config.base_url)
        is_same_origin = parsed.scheme == base_parsed.scheme and parsed.netloc == base_parsed.netloc
        has_signed_access = bool(parse_qs(parsed.query).get("access"))

        headers = {"User-Agent": "ComfyUI-Scenepond/0.1.0"}
        if not has_signed_access and is_same_origin:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = dest_path.with_suffix(dest_path.suffix + f".{uuid.uuid4().hex[:8]}.part")
        try:
            resp_ctx = self.session.get(
                raw_url,
                headers=headers,
                stream=True,
                allow_redirects=True,
                timeout=(15.0, 300.0),
            )
            with resp_ctx as resp:
                if resp.status_code in (401, 403) and has_signed_access and is_same_origin:
                    auth_headers = {
                        "User-Agent": "ComfyUI-Scenepond/0.1.0",
                        "Authorization": f"Bearer {self.config.api_key}",
                    }
                    with self.session.get(
                        raw_url,
                        headers=auth_headers,
                        stream=True,
                        allow_redirects=False,
                        timeout=(15.0, 300.0),
                    ) as retry_resp:
                        self._write_stream_or_raise(retry_resp, temp_path)
                else:
                    self._write_stream_or_raise(resp, temp_path)
            os.replace(temp_path, dest_path)
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass
        return dest_path

    def _write_stream_or_raise(self, resp: requests.Response, temp_path: Path) -> None:
        if resp.status_code != 200:
            payload = self._decode_json(resp)
            err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            code = err_obj.get("code") or payload.get("code")
            msg = err_obj.get("message") or payload.get("message") or f"HTTP {resp.status_code}"
            raise ScenepondAPIError(
                f"下载成品失败 / Artifact download failed (HTTP {resp.status_code}, code={code}): {msg}",
                status_code=resp.status_code,
                code=code,
            )
        with temp_path.open("wb") as handle:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                if chunk:
                    handle.write(chunk)

    def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.4,
        json_object: bool = False,
    ) -> str:
        url = f"{self.config.base_url}/v1/chat/completions"
        body: dict[str, Any] = {
            "model": model.strip(),
            "messages": messages,
            "temperature": float(temperature),
        }
        if json_object:
            body["response_format"] = {"type": "json_object"}

        resp = self.session.post(
            url,
            headers=self._auth_headers({"Content-Type": "application/json"}),
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            timeout=(10.0, 120.0),
        )
        payload = self._decode_json(resp)
        if resp.status_code != 200:
            err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            msg = err_obj.get("message") or payload.get("message") or resp.text
            raise ScenepondAPIError(
                f"调用分镜/文案模型失败 / Chat completion failed (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
            )
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ScenepondAPIError(f"Empty choices from /v1/chat/completions: {payload}")
        content = ((choices[0] or {}).get("message") or {}).get("content", "")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        return str(content).strip()

    @staticmethod
    def _decode_json(resp: requests.Response) -> dict[str, Any]:
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                return parsed
            return {"data": parsed}
        except ValueError:
            return {}
