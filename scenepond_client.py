from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urljoin, urlparse

import requests

DEFAULT_BASE_URL = "https://open.scenepond.ai"
OFFICIAL_API_HOSTS: frozenset[str] = frozenset(
    {
        "open.scenepond.ai",
        "api.scenepond.ai",
    }
)
OFFICIAL_MEDIA_HOSTS: frozenset[str] = frozenset(
    {
        "open.scenepond.ai",
        "api.scenepond.ai",
        "media.scenepond.ai",
    }
)
MAX_ARTIFACT_REDIRECTS = 5
REDIRECT_STATUS_CODES = (301, 302, 303, 307, 308)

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


def normalize_base_url(base_url: str | None) -> str:
    """Validates and normalizes the Scenepond API root strictly to official HTTPS hosts."""
    cleaned = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if not cleaned:
        cleaned = DEFAULT_BASE_URL
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    parsed = urlparse(cleaned)
    hostname = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid Scenepond base_url port: {base_url!r}") from exc

    if (
        parsed.scheme != "https"
        or not hostname
        or hostname not in OFFICIAL_API_HOSTS
        or port not in (None, 443)
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        allowed = ", ".join(sorted(OFFICIAL_API_HOSTS))
        raise ValueError(
            f"Untrusted or invalid Scenepond base_url {base_url!r}; "
            f"only official HTTPS hosts ({allowed}) are permitted."
        )
    return f"https://{hostname}"


def validate_artifact_download_url(
    url: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
) -> str:
    """Ensures an artifact or redirect URL points exclusively to official Scenepond HTTPS hosts."""
    raw = (url or "").strip()
    if not raw:
        raise ScenepondAPIError(
            "Artifact download URL is empty.",
            code="invalid_artifact_url",
        )
    if raw.startswith("/") and not raw.startswith("//"):
        norm_base = normalize_base_url(base_url)
        raw = f"{norm_base}{raw}"

    parsed = urlparse(raw)
    hostname = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise ScenepondAPIError(
            f"Invalid port in artifact URL: {url!r}",
            code="untrusted_artifact_host",
        ) from exc

    if (
        parsed.scheme != "https"
        or not hostname
        or hostname not in OFFICIAL_MEDIA_HOSTS
        or port not in (None, 443)
        or parsed.username
        or parsed.password
        or not parsed.path.startswith("/")
    ):
        allowed = ", ".join(sorted(OFFICIAL_MEDIA_HOSTS))
        raise ScenepondAPIError(
            f"Refusing to download artifact from untrusted URL {raw!r}; "
            f"only official HTTPS hosts ({allowed}) are allowed.",
            code="untrusted_artifact_host",
        )
    return raw


def _safe_error_message(payload: dict[str, Any], status_code: int) -> str:
    """Extracts structured JSON error text without echoing arbitrary upstream response bodies."""
    err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    raw_msg = err_obj.get("message") or payload.get("message")
    if isinstance(raw_msg, str) and raw_msg.strip():
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", raw_msg.strip())
        return cleaned[:300]
    return f"HTTP {status_code}"


@dataclass(frozen=True)
class ScenepondConnectionConfig:
    api_key: str = field(default="", repr=False)
    base_url: str = DEFAULT_BASE_URL
    max_reservation: int = 0
    poll_interval_sec: float = 4.0
    timeout_sec: float = 900.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", normalize_base_url(self.base_url))


def fetch_live_pricing_schemas(
    base_url: str | None = None,
    *,
    session: requests.Session | None = None,
    timeout_sec: float = 2.5,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetches public scenepond-task model schemas from GET /api/pricing with graceful offline fallback."""
    try:
        norm_url = normalize_base_url(base_url)
    except ValueError:
        return {}

    now = time.monotonic()
    if not force_refresh and norm_url in _PRICING_SCHEMA_CACHE:
        cached_at, schemas = _PRICING_SCHEMA_CACHE[norm_url]
        if (now - cached_at) < _PRICING_CACHE_TTL_SEC:
            return schemas

    http = session or requests.Session()
    try:
        resp = http.get(
            f"{norm_url}/api/pricing",
            headers={"Accept": "application/json", "User-Agent": "ComfyUI-Scenepond/0.2.0"},
            allow_redirects=False,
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


def resolve_operator_base_url(config_file: Path | None = None) -> str:
    """Reads the API root exclusively from local operator settings (env or scenepond_config.json)
    and enforces the official HTTPS host allowlist. Workflow graphs cannot override the API host.
    """
    env_url = os.environ.get("SCENEPOND_BASE_URL", "").strip()
    if env_url:
        return normalize_base_url(env_url)

    cfg_path = config_file or (Path(__file__).resolve().parent / "scenepond_config.json")
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                file_url = str(loaded.get("base_url", "")).strip()
                if file_url:
                    return normalize_base_url(file_url)
        except (OSError, json.JSONDecodeError):
            pass

    return DEFAULT_BASE_URL


def resolve_connection_config(
    *,
    config: ScenepondConnectionConfig | None = None,
    api_key: str = "",
    max_reservation: int = 0,
    poll_interval_sec: float = 4.0,
    timeout_sec: float = 900.0,
    config_file: Path | None = None,
    include_ambient_key: bool = True,
) -> ScenepondConnectionConfig:
    resolved_key = api_key.strip()
    resolved_max_res = max_reservation
    resolved_poll = poll_interval_sec
    resolved_timeout = timeout_sec

    if config is not None:
        if resolved_key in PLACEHOLDER_KEYS:
            resolved_key = config.api_key.strip()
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

    if include_ambient_key:
        if resolved_key in PLACEHOLDER_KEYS:
            env_key = os.environ.get("SCENEPOND_API_KEY", "").strip()
            if env_key not in PLACEHOLDER_KEYS:
                resolved_key = env_key
        if resolved_key in PLACEHOLDER_KEYS:
            file_key = str(file_data.get("api_key", "")).strip()
            if file_key not in PLACEHOLDER_KEYS:
                resolved_key = file_key
    elif resolved_key in PLACEHOLDER_KEYS:
        # Leave ambient env/file credentials out of the graph-passing config object;
        # each executing node reads them only at run time.
        resolved_key = ""

    resolved_url = (
        config.base_url
        if config is not None
        else resolve_operator_base_url(config_file=cfg_path)
    )

    if include_ambient_key and resolved_key in PLACEHOLDER_KEYS:
        raise ScenepondAPIError(
            "Missing Scenepond API key. Enter api_key on the node, connect Scenepond API Config, "
            "set SCENEPOND_API_KEY, or create scenepond_config.json in the custom node directory. "
            "Get an API key ($1 trial or $10 non-expiring Creator Pack, $0 on failed tasks): "
            "https://open.scenepond.ai/en/keys?utm_source=comfyui_node&utm_medium=missing_key_hint&utm_campaign=comfyui_scenepond"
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
        # Enforce official host allowlist even if config was constructed weirdly.
        normalize_base_url(config.base_url)
        self.config = config
        self.session = session or requests.Session()

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "User-Agent": "ComfyUI-Scenepond/0.2.0",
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
        # Scenepond strictly requires a single multipart file part named "file" with no extra fields.
        resp = self.session.post(
            url,
            headers=self._auth_headers(),
            files={"file": (filename, png_bytes, "image/png")},
            allow_redirects=False,
            timeout=(10.0, 90.0),
        )
        payload = self._decode_json(resp)
        if resp.status_code not in (200, 201) or not payload.get("success"):
            code = payload.get("code") or (payload.get("error") or {}).get("code")
            msg = _safe_error_message(payload, resp.status_code)
            raise ScenepondAPIError(
                f"Reference image upload failed (HTTP {resp.status_code}, code={code}): {msg}",
                status_code=resp.status_code,
                code=code,
            )

        data = payload.get("data") or {}
        reference = str(data.get("reference", "")).strip()
        if not reference.startswith("scenepond-input://"):
            raise ScenepondAPIError(
                "Unexpected /v1/media/images response without scenepond-input:// reference."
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
                allow_redirects=False,
                timeout=(10.0, 45.0),
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            if recovery_key and supports_receipt_recovery(model_clean):
                recovered = self.try_recover_receipt(recovery_key)
                if recovered is not None:
                    return recovered
            recovery_hint = (
                f" Idempotency-Key={recovery_key} (check receipt or console task history)"
                if recovery_key
                else ""
            )
            raise ScenepondAPIError(
                "POST /v1/tasks timed out; auto-resubmit disabled to prevent duplicate charges. "
                f"Check your Scenepond console task list before retrying.{recovery_hint}"
            ) from exc

        raw_payload = self._decode_json(resp)
        if resp.status_code not in (200, 201, 202):
            err_obj = raw_payload.get("error") if isinstance(raw_payload.get("error"), dict) else {}
            code = err_obj.get("code") or raw_payload.get("code")
            msg = _safe_error_message(raw_payload, resp.status_code)
            retryable = err_obj.get("retryable")
            raise ScenepondAPIError(
                f"Task submission failed (HTTP {resp.status_code}, code={code}): {msg}",
                status_code=resp.status_code,
                code=code,
                retryable=retryable if isinstance(retryable, bool) else None,
            )

        payload = _extract_task_object(raw_payload)
        if not payload.get("task_id"):
            raise ScenepondAPIError("POST /v1/tasks response did not include a task_id.")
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
                resp = self.session.get(
                    url,
                    headers=self._auth_headers(),
                    allow_redirects=False,
                    timeout=(10.0, 20.0),
                )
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
        resp = self.session.get(
            url,
            headers=self._auth_headers(),
            allow_redirects=False,
            timeout=(10.0, 30.0),
        )
        raw_payload = self._decode_json(resp)
        if resp.status_code != 200:
            err_obj = raw_payload.get("error") if isinstance(raw_payload.get("error"), dict) else {}
            code = err_obj.get("code") or raw_payload.get("code")
            msg = _safe_error_message(raw_payload, resp.status_code)
            raise ScenepondAPIError(
                f"Failed to query task {clean_id} (HTTP {resp.status_code}): {msg}",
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
                        f"[ComfyUI-Scenepond] Local polling interrupted. The task continues running in the cloud; "
                        f"use the Scenepond Fetch / Resume Task node to retrieve results for free: task_id={task_id}"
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
                        f"[ComfyUI-Scenepond] task_id={task_id} notice ({att_code}): {att_msg} — "
                        "continuing safe polling without resubmitting paid requests."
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
                    charge_note = " [Not charged]"
                elif charged is True:
                    charge_note = " [Charged]"
                raise ScenepondAPIError(
                    f"Task {task_id} failed ({code}){charge_note}: {msg}",
                    code=code,
                    task_id=task_id,
                    retryable=retryable if isinstance(retryable, bool) else None,
                    charged=charged if isinstance(charged, bool) else None,
                )

            if time.monotonic() >= deadline:
                raise ScenepondAPIError(
                    f"Timed out waiting for task ({self.config.timeout_sec:.0f}s, status={status}). "
                    f"Do not blindly resubmit! Paste task_id={task_id} into Scenepond Fetch / Resume Task to retrieve results for free.",
                    code="poll_timeout",
                    task_id=task_id,
                )

            current = None
            time.sleep(self.config.poll_interval_sec)

    def list_artifacts(self, task_id: str) -> list[dict[str, Any]]:
        clean_id = task_id.strip()
        url = f"{self.config.base_url}/v1/tasks/{quote(clean_id, safe='')}/artifacts"
        resp = self.session.get(
            url,
            headers=self._auth_headers(),
            allow_redirects=False,
            timeout=(10.0, 30.0),
        )
        payload = self._decode_json(resp)
        if resp.status_code != 200:
            err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            code = err_obj.get("code") or payload.get("code")
            msg = _safe_error_message(payload, resp.status_code)
            raise ScenepondAPIError(
                f"Failed to list artifacts for {clean_id} (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                code=code,
                task_id=clean_id,
            )
        artifacts = payload.get("artifacts")
        if not isinstance(artifacts, list) and isinstance(payload.get("data"), dict):
            artifacts = payload["data"].get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            legacy_url = payload.get("legacy_content_url")
            if isinstance(legacy_url, str) and legacy_url.strip():
                validated_legacy = validate_artifact_download_url(
                    legacy_url, base_url=self.config.base_url
                )
                return [
                    {
                        "key": "video",
                        "type": "video",
                        "mime_type": "video/mp4",
                        "content_url": validated_legacy,
                    }
                ]
            raise ScenepondAPIError(
                f"No downloadable artifacts returned for task {clean_id}.",
                task_id=clean_id,
            )

        validated_artifacts: list[dict[str, Any]] = []
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            raw_content_url = str(item.get("content_url") or "").strip()
            checked_url = validate_artifact_download_url(
                raw_content_url, base_url=self.config.base_url
            )
            validated_artifacts.append({**item, "content_url": checked_url})
        if not validated_artifacts:
            raise ScenepondAPIError(
                f"No valid downloadable artifacts returned for task {clean_id}.",
                task_id=clean_id,
            )
        return validated_artifacts

    def download_artifact(self, content_url: str, dest_path: Path) -> Path:
        """Downloads an artifact atomically while validating the initial URL and every redirect hop
        against OFFICIAL_MEDIA_HOSTS.

        Signed `?access=` capability URLs omit Authorization so Scenepond's Media Edge 307 redirect
        works without cross-origin credential exposure; same-origin unsigned URLs (or 401/403 fallback)
        use Bearer authentication strictly on the API origin.
        """
        current_url = validate_artifact_download_url(
            content_url, base_url=self.config.base_url
        )
        base_parsed = urlparse(self.config.base_url)

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = dest_path.with_suffix(dest_path.suffix + f".{uuid.uuid4().hex[:8]}.part")

        force_same_origin_auth = False
        try:
            hops = 0
            while True:
                parsed = urlparse(current_url)
                is_same_origin = (
                    parsed.scheme == base_parsed.scheme
                    and (parsed.hostname or "").lower() == (base_parsed.hostname or "").lower()
                )
                has_signed_access = bool(parse_qs(parsed.query).get("access"))

                headers = {"User-Agent": "ComfyUI-Scenepond/0.2.0"}
                if is_same_origin and (force_same_origin_auth or not has_signed_access):
                    headers["Authorization"] = f"Bearer {self.config.api_key}"

                with self.session.get(
                    current_url,
                    headers=headers,
                    stream=True,
                    allow_redirects=False,
                    timeout=(15.0, 300.0),
                ) as resp:
                    if (
                        resp.status_code in (401, 403)
                        and hops == 0
                        and has_signed_access
                        and is_same_origin
                        and not force_same_origin_auth
                    ):
                        force_same_origin_auth = True
                        continue

                    if resp.status_code in REDIRECT_STATUS_CODES:
                        if hops >= MAX_ARTIFACT_REDIRECTS:
                            raise ScenepondAPIError(
                                f"Artifact download exceeded maximum redirects ({MAX_ARTIFACT_REDIRECTS}).",
                                status_code=resp.status_code,
                                code="too_many_redirects",
                            )
                        resp_headers = getattr(resp, "headers", None) or {}
                        location = str(resp_headers.get("Location") or resp_headers.get("location") or "").strip()
                        if not location:
                            raise ScenepondAPIError(
                                f"Artifact redirect (HTTP {resp.status_code}) missing Location header.",
                                status_code=resp.status_code,
                                code="invalid_redirect",
                            )
                        resolved_target = urljoin(current_url, location)
                        current_url = validate_artifact_download_url(
                            resolved_target, base_url=self.config.base_url
                        )
                        force_same_origin_auth = False
                        hops += 1
                        continue

                    self._write_stream_or_raise(resp, temp_path)
                    break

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
            msg = _safe_error_message(payload, resp.status_code)
            raise ScenepondAPIError(
                f"Artifact download failed (HTTP {resp.status_code}, code={code}): {msg}",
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
            allow_redirects=False,
            timeout=(10.0, 120.0),
        )
        payload = self._decode_json(resp)
        if resp.status_code != 200:
            msg = _safe_error_message(payload, resp.status_code)
            raise ScenepondAPIError(
                f"Chat completion failed (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
            )
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ScenepondAPIError("Empty choices returned from /v1/chat/completions.")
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
