from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import requests
from PIL import Image

import importlib
import importlib.util

REPO_ROOT = Path(__file__).resolve().parents[1]
_PKG_NAME = "comfyui_scenepond_pkg"
if _PKG_NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        _PKG_NAME,
        REPO_ROOT / "__init__.py",
        submodule_search_locations=[str(REPO_ROOT)],
    )
    assert _spec is not None and _spec.loader is not None
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_PKG_NAME] = _mod
    _spec.loader.exec_module(_mod)

comfy_pkg = sys.modules[_PKG_NAME]
client_mod = importlib.import_module(f"{_PKG_NAME}.scenepond_client")
nodes_mod = importlib.import_module(f"{_PKG_NAME}.nodes")
media_mod = importlib.import_module(f"{_PKG_NAME}.media_utils")

CJK_PATTERN = re.compile(r"[\u4e00-\u9fff]")


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: dict[str, Any] | None = None,
        content: bytes = b"",
        headers: dict[str, str] | None = None,
        raw_text: str | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.headers = headers or {}
        if raw_text is not None:
            self.text = raw_text
        elif json_data is not None:
            self.text = json.dumps(json_data)
        else:
            self.text = content.decode("utf-8", errors="ignore")

    def json(self) -> Any:
        if self._json_data is None:
            raise ValueError("Not JSON")
        return self._json_data

    def iter_content(self, chunk_size: int = 8192):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i : i + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.post_handlers: list[Any] = []
        self.get_handlers: list[Any] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": "POST", "url": url, **kwargs})
        handler = self.post_handlers.pop(0)
        if isinstance(handler, BaseException):
            raise handler
        if callable(handler):
            return handler(url, kwargs)
        return handler

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        handler = self.get_handlers.pop(0)
        if isinstance(handler, BaseException):
            raise handler
        if callable(handler):
            return handler(url, kwargs)
        return handler


def make_test_png_bytes(color: tuple[int, int, int] = (40, 120, 220)) -> bytes:
    img = Image.new("RGB", (32, 32), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class ComfyUIScenepondTest(unittest.TestCase):
    def setUp(self) -> None:
        client_mod._UPLOAD_CACHE.clear()
        client_mod._PRICING_SCHEMA_CACHE.clear()

    def test_all_nodes_conform_to_comfyui_contract(self) -> None:
        os.environ["SCENEPOND_DISABLE_DYNAMIC_CATALOG"] = "1"
        try:
            mappings = comfy_pkg.NODE_CLASS_MAPPINGS
            displays = comfy_pkg.NODE_DISPLAY_NAME_MAPPINGS
            self.assertEqual(set(mappings.keys()), set(displays.keys()))
            self.assertEqual(len(mappings), 9)

            for name, cls in mappings.items():
                input_types = cls.INPUT_TYPES()
                self.assertIn("required", input_types, f"{name} missing required INPUT_TYPES")
                self.assertTrue(hasattr(cls, "RETURN_TYPES"))
                self.assertTrue(hasattr(cls, "FUNCTION"))
                self.assertTrue(callable(getattr(cls, cls.FUNCTION)))
        finally:
            os.environ.pop("SCENEPOND_DISABLE_DYNAMIC_CATALOG", None)

    def test_base_url_locked_to_official_https_hosts_and_absent_from_workflow_inputs(self) -> None:
        # 1) Workflow graphs cannot pass base_url into ScenepondConfigNode
        cfg_inputs = nodes_mod.ScenepondConfigNode.INPUT_TYPES()
        self.assertNotIn("base_url", cfg_inputs.get("required", {}))
        self.assertNotIn("base_url", cfg_inputs.get("optional", {}))

        # 2) Official hosts normalize cleanly (including trailing /v1)
        self.assertEqual(client_mod.normalize_base_url(None), "https://open.scenepond.ai")
        self.assertEqual(
            client_mod.normalize_base_url("https://open.scenepond.ai/v1/"),
            "https://open.scenepond.ai",
        )
        self.assertEqual(
            client_mod.normalize_base_url("https://api.scenepond.ai/v1"),
            "https://api.scenepond.ai",
        )

        # 3) Untrusted hosts, HTTP scheme, non-443 ports, userinfo, and local-only addresses are rejected
        untrusted_urls = [
            "http://open.scenepond.ai",
            "http://127.0.0.1:8188",
            "https://127.0.0.1",
            "http://localhost:8080",
            "http://169.254.169.254/latest/meta-data",
            "https://evil.example.com",
            "https://open.scenepond.ai.evil.com",
            "https://open.scenepond.ai:8443",
            "https://user:secret@open.scenepond.ai",
            "https://open.scenepond.ai/custom/prefix",
        ]
        for bad_url in untrusted_urls:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    client_mod.normalize_base_url(bad_url)
                with self.assertRaises(ValueError):
                    client_mod.ScenepondConnectionConfig(api_key="sk-test", base_url=bad_url)

        # 4) Operator env / config file with untrusted host is also rejected
        with patch.dict(os.environ, {"SCENEPOND_BASE_URL": "http://127.0.0.1:9000"}, clear=False):
            with self.assertRaises(ValueError):
                client_mod.resolve_connection_config(api_key="sk-test")

        # 5) Raw non-JSON upstream error bodies are never echoed into exception strings
        session = FakeSession()
        session.get_handlers.append(
            FakeResponse(502, json_data=None, raw_text="<html>INTERNAL_LOCAL_SECRET_BODY</html>")
        )
        cfg = client_mod.ScenepondConnectionConfig(api_key="sk-test")
        client = client_mod.ScenepondClient(cfg, session=session)  # type: ignore[arg-type]
        with self.assertRaises(client_mod.ScenepondAPIError) as ctx:
            client.get_task("task_123")
        self.assertNotIn("INTERNAL_LOCAL_SECRET_BODY", str(ctx.exception))

    def test_artifact_download_enforces_official_hosts_across_every_redirect_hop(self) -> None:
        cfg = client_mod.ScenepondConnectionConfig(api_key="sk-secret-token")

        # 1) Valid 307 redirect from open.scenepond.ai -> media.scenepond.ai succeeds without leaking Authorization
        session_ok = FakeSession()
        signed_api_url = (
            "https://open.scenepond.ai/v1/tasks/task_1/artifacts/video/content"
            "?access=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopq"
        )
        media_edge_url = (
            "https://media.scenepond.ai/v1/tasks/task_1/artifacts/video/content"
            "?access=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopq"
        )
        session_ok.get_handlers.append(
            FakeResponse(307, headers={"Location": media_edge_url})
        )
        session_ok.get_handlers.append(
            FakeResponse(200, content=b"VERIFIED_EDGE_MP4_BYTES")
        )
        client_ok = client_mod.ScenepondClient(cfg, session=session_ok)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = client_ok.download_artifact(signed_api_url, Path(tmpdir) / "edge.mp4")
            self.assertEqual(out_file.read_bytes(), b"VERIFIED_EDGE_MP4_BYTES")
            self.assertEqual(len(session_ok.calls), 2)
            for call in session_ok.calls:
                self.assertIs(call.get("allow_redirects"), False)
                self.assertNotIn("Authorization", call["headers"])

            # 2) Unsigned same-origin URL sends Authorization on hop 0, strips Authorization when redirected to media.scenepond.ai
            session_auth = FakeSession()
            session_auth.get_handlers.append(
                FakeResponse(302, headers={"Location": media_edge_url})
            )
            session_auth.get_handlers.append(
                FakeResponse(200, content=b"UNSIGNED_TO_EDGE_MP4")
            )
            client_auth = client_mod.ScenepondClient(cfg, session=session_auth)  # type: ignore[arg-type]
            out_auth = client_auth.download_artifact(
                "https://open.scenepond.ai/v1/tasks/task_1/artifacts/video/content",
                Path(tmpdir) / "unsigned.mp4",
            )
            self.assertEqual(out_auth.read_bytes(), b"UNSIGNED_TO_EDGE_MP4")
            self.assertEqual(
                session_auth.calls[0]["headers"].get("Authorization"),
                "Bearer sk-secret-token",
            )
            self.assertNotIn("Authorization", session_auth.calls[1]["headers"])

            # 3) Redirect to local-only or third-party host is blocked BEFORE issuing the second GET
            for bad_redirect in (
                "http://127.0.0.1:8188/system_stats",
                "https://127.0.0.1/secret",
                "https://evil.example.com/steal.mp4",
                "http://media.scenepond.ai/v1/tasks/task_1/artifacts/video/content",
            ):
                with self.subTest(bad_redirect=bad_redirect):
                    session_bad = FakeSession()
                    session_bad.get_handlers.append(
                        FakeResponse(307, headers={"Location": bad_redirect})
                    )
                    client_bad = client_mod.ScenepondClient(cfg, session=session_bad)  # type: ignore[arg-type]
                    with self.assertRaises(client_mod.ScenepondAPIError) as err_ctx:
                        client_bad.download_artifact(signed_api_url, Path(tmpdir) / "blocked.mp4")
                    self.assertEqual(err_ctx.exception.code, "untrusted_artifact_host")
                    self.assertEqual(
                        len(session_bad.calls),
                        1,
                        "Must block untrusted redirect Location before making a request to it",
                    )

            # 4) list_artifacts rejects untrusted content_url or legacy_content_url immediately
            for bad_payload in (
                {"artifacts": [{"key": "v", "type": "video", "content_url": "http://127.0.0.1:8000/a.mp4"}]},
                {"legacy_content_url": "https://attacker.example.org/a.mp4"},
            ):
                session_list = FakeSession()
                session_list.get_handlers.append(FakeResponse(200, json_data=bad_payload))
                client_list = client_mod.ScenepondClient(cfg, session=session_list)  # type: ignore[arg-type]
                with self.assertRaises(client_mod.ScenepondAPIError):
                    client_list.list_artifacts("task_bad")

    def test_default_ui_is_english_and_comfyui_locales_zh_matches_all_nodes(self) -> None:
        os.environ["SCENEPOND_DISABLE_DYNAMIC_CATALOG"] = "1"
        try:
            mappings = comfy_pkg.NODE_CLASS_MAPPINGS
            displays = comfy_pkg.NODE_DISPLAY_NAME_MAPPINGS

            for node_key, display_name in displays.items():
                self.assertIsNone(
                    CJK_PATTERN.search(display_name),
                    f"Default display name for {node_key} must be English: {display_name!r}",
                )

            for node_key, cls in mappings.items():
                input_types = cls.INPUT_TYPES()
                serialized = json.dumps(input_types, ensure_ascii=False)
                self.assertIsNone(
                    CJK_PATTERN.search(serialized),
                    f"Default INPUT_TYPES for {node_key} must be English: {serialized}",
                )

            js_text = (REPO_ROOT / "web" / "js" / "scenepond_preview.js").read_text(encoding="utf-8")
            self.assertIsNone(CJK_PATTERN.search(js_text), "Preview JS default UI must be English")

            # Verify ComfyUI locales/zh/ structure (ComfyUI PR #6558)
            zh_main = json.loads((REPO_ROOT / "locales" / "zh" / "main.json").read_text(encoding="utf-8"))
            zh_defs = json.loads((REPO_ROOT / "locales" / "zh" / "nodeDefs.json").read_text(encoding="utf-8"))
            self.assertIn("nodeCategories", zh_main)
            self.assertEqual(set(zh_defs.keys()), set(mappings.keys()))
            for node_key, cls in mappings.items():
                node_def = zh_defs[node_key]
                self.assertTrue(node_def.get("display_name"))
                all_inputs = {
                    **cls.INPUT_TYPES().get("required", {}),
                    **cls.INPUT_TYPES().get("optional", {}),
                }
                self.assertEqual(
                    set(node_def.get("inputs", {}).keys()),
                    set(all_inputs.keys()),
                    f"locales/zh/nodeDefs.json inputs mismatch on {node_key}",
                )
        finally:
            os.environ.pop("SCENEPOND_DISABLE_DYNAMIC_CATALOG", None)

    def test_upload_reference_image_single_part_and_account_isolated_cache(self) -> None:
        session = FakeSession()
        png_bytes = make_test_png_bytes()
        uuid_1 = "123e4567-e89b-42d3-a456-426614174000"
        uuid_2 = "223e4567-e89b-42d3-a456-426614174001"
        session.post_handlers.append(
            FakeResponse(
                201,
                {
                    "success": True,
                    "data": {
                        "id": f"img_{uuid_1}",
                        "reference": f"scenepond-input://{uuid_1}",
                        "expires_at": 4102444800,
                    },
                },
            )
        )
        session.post_handlers.append(
            FakeResponse(
                201,
                {
                    "success": True,
                    "data": {
                        "id": f"img_{uuid_2}",
                        "reference": f"scenepond-input://{uuid_2}",
                        "expires_at": 4102444800,
                    },
                },
            )
        )

        cfg_a = client_mod.ScenepondConnectionConfig(api_key="sk-account-a")
        client_a = client_mod.ScenepondClient(cfg_a, session=session)  # type: ignore[arg-type]

        ref1 = client_a.upload_reference_image(png_bytes)
        ref1_cached = client_a.upload_reference_image(png_bytes)
        self.assertEqual(ref1, f"scenepond-input://{uuid_1}")
        self.assertEqual(ref1_cached, ref1)
        self.assertEqual(len(session.calls), 1, "Same account + same SHA256 must hit upload cache")

        first_call = session.calls[0]
        self.assertEqual(set(first_call["files"].keys()), {"file"})
        self.assertNotIn("data", first_call)

        cfg_b = client_mod.ScenepondConnectionConfig(api_key="sk-account-b")
        client_b = client_mod.ScenepondClient(cfg_b, session=session)  # type: ignore[arg-type]
        ref2 = client_b.upload_reference_image(png_bytes)
        self.assertEqual(ref2, f"scenepond-input://{uuid_2}")
        self.assertEqual(len(session.calls), 2)

    def test_seedance_timeout_recovers_via_receipt_without_double_post(self) -> None:
        session = FakeSession()
        session.post_handlers.append(requests.ReadTimeout("gateway read timed out"))
        session.get_handlers.append(
            FakeResponse(
                200,
                {
                    "task_id": "task_recovered_001",
                    "model": "scenepond-cs/seedance-2.5/image-to-video",
                    "status": "queued",
                    "progress": 0,
                },
            )
        )

        cfg = client_mod.ScenepondConnectionConfig(api_key="sk-test")
        client = client_mod.ScenepondClient(cfg, session=session)  # type: ignore[arg-type]

        result = client.submit_task(
            "scenepond-cs/seedance-2.5/image-to-video",
            {"prompt": "test", "image_url": "https://example.com/a.png"},
        )
        self.assertEqual(result["task_id"], "task_recovered_001")
        post_calls = [c for c in session.calls if c["method"] == "POST"]
        get_calls = [c for c in session.calls if c["method"] == "GET"]
        self.assertEqual(len(post_calls), 1, "Must NEVER send a second POST /v1/tasks on timeout")
        self.assertIn("Idempotency-Key", post_calls[0]["headers"])
        self.assertEqual(len(get_calls), 1)
        self.assertIn("/v1/tasks/receipts/", get_calls[0]["url"])

    def test_non_seedance_timeout_never_retries_post(self) -> None:
        session = FakeSession()
        session.post_handlers.append(requests.ReadTimeout("timed out"))
        cfg = client_mod.ScenepondConnectionConfig(api_key="sk-test")
        client = client_mod.ScenepondClient(cfg, session=session)  # type: ignore[arg-type]

        with self.assertRaises(client_mod.ScenepondAPIError):
            client.submit_task("alibaba/wan-3.0/text-to-video", {"prompt": "lake"})
        self.assertEqual(len(session.calls), 1)

    def test_cross_route_video_parameter_adaptation(self) -> None:
        # 1. CS Seedance omits generate_audio and maps image_url + end_image_url
        cs_params = nodes_mod.build_video_parameters(
            "scenepond-cs/seedance-2.5/image-to-video",
            prompt="walk forward",
            resolution="480p",
            aspect_ratio="9:16",
            duration=5,
            generate_audio=True,
            first_frame_ref="scenepond-input://123e4567-e89b-42d3-a456-426614174000",
            last_frame_ref="scenepond-input://223e4567-e89b-42d3-a456-426614174000",
        )
        self.assertNotIn("generate_audio", cs_params)
        self.assertEqual(
            cs_params["image_url"],
            "scenepond-input://123e4567-e89b-42d3-a456-426614174000",
        )
        self.assertEqual(
            cs_params["end_image_url"],
            "scenepond-input://223e4567-e89b-42d3-a456-426614174000",
        )

        # 2. Wan 3.0 uses start_image_url and audio
        wan_params = nodes_mod.build_video_parameters(
            "alibaba/wan-3.0/image-to-video",
            prompt="orbit product",
            resolution="720p",
            aspect_ratio="adaptive",
            duration=5,
            generate_audio=False,
            seed=42,
            first_frame_ref="scenepond-input://123e4567-e89b-42d3-a456-426614174000",
        )
        self.assertEqual(
            wan_params["start_image_url"],
            "scenepond-input://123e4567-e89b-42d3-a456-426614174000",
        )
        self.assertNotIn("image_url", wan_params)
        self.assertIs(wan_params["audio"], False)
        self.assertEqual(wan_params["seed"], 42)

        # 3. JS Seedance omits generate_audio and skips unsupported adaptive ratio
        js_params = nodes_mod.build_video_parameters(
            "scenepond-js/seedance-2.5/image-to-video",
            prompt="camera push",
            resolution="720p",
            aspect_ratio="adaptive",
            duration=5,
            generate_audio=True,
            first_frame_ref="https://example.com/start.png",
        )
        self.assertNotIn("generate_audio", js_params)
        self.assertNotIn("aspect_ratio", js_params)
        self.assertEqual(js_params["image_url"], "https://example.com/start.png")

        # 4. MiniMax H3-Max normalizes 720p -> 768P and sets prompt_expansion_mode
        mm_params = nodes_mod.build_video_parameters(
            "minimax/h3-max/text-to-video",
            prompt="epic battle",
            resolution="720p",
            aspect_ratio="16:9",
            duration=5,
            generate_audio=True,
        )
        self.assertEqual(mm_params["resolution"], "768P")
        self.assertEqual(mm_params["prompt_expansion_mode"], "balanced")

        # 5. HappyWan-JH supports up to 45s one-take duration
        hw_params = nodes_mod.build_video_parameters(
            "alibaba/happywan-jh/text-to-video",
            prompt="45s monologue with lip sync",
            resolution="480p",
            aspect_ratio="9:16",
            duration=45,
            generate_audio=True,
        )
        self.assertEqual(hw_params["duration"], 45)

        # 6. Kling 4.5 Preview · KS forces 480p, supports 28s 9-grid duration, omits aspect_ratio on i2v, sets generate_audio=True
        ks_params = nodes_mod.build_video_parameters(
            "scenepond-ks/kling-v4.5-preview/image-to-video",
            prompt="9-grid 28s tokusatsu fight",
            resolution="1080p",
            aspect_ratio="9:16",
            duration=28,
            generate_audio=False,
            first_frame_ref="https://open.scenepond.ai/showcase/kling-4.5-skyfall-grid.jpg",
        )
        self.assertEqual(ks_params["resolution"], "480p")
        self.assertEqual(ks_params["duration"], 28)
        self.assertIs(ks_params["generate_audio"], True)
        self.assertNotIn("aspect_ratio", ks_params)
        self.assertEqual(
            ks_params["image_url"],
            "https://open.scenepond.ai/showcase/kling-4.5-skyfall-grid.jpg",
        )

        # 7. Live /api/pricing schema adaptation
        live_schema = {
            "properties": {
                "prompt": {"type": "string"},
                "duration": {"type": "integer"},
                "resolution": {"type": "string"},
                "aspect_ratio": {"type": "string"},
                "generate_audio": {"type": "boolean", "const": True},
                "image_urls": {"type": "array"},
            }
        }
        adapted = nodes_mod.build_video_parameters(
            "scenepond-js/seedance-2.5/image-to-video",
            prompt="live schema test",
            resolution="720p",
            aspect_ratio="16:9",
            duration=5,
            generate_audio=False,
            first_frame_ref="scenepond-input://123e4567-e89b-42d3-a456-426614174000",
            live_schema=live_schema,
        )
        self.assertIs(adapted["generate_audio"], True)
        self.assertEqual(
            adapted["image_urls"],
            ["scenepond-input://123e4567-e89b-42d3-a456-426614174000"],
        )

    def test_submitting_state_attention_and_pricing_discovery(self) -> None:
        session = FakeSession()
        session.get_handlers.append(
            FakeResponse(
                200,
                {
                    "data": [
                        {
                            "model_name": "scenepond-js/seedance-2.5/text-to-video",
                            "supported_endpoint_types": ["scenepond-task"],
                            "parameters_schema": {"properties": {"prompt": {"type": "string"}}},
                        }
                    ]
                },
            )
        )
        schemas = client_mod.fetch_live_pricing_schemas(
            "https://open.scenepond.ai", session=session, force_refresh=True  # type: ignore[arg-type]
        )
        self.assertIn("scenepond-js/seedance-2.5/text-to-video", schemas)

        session.get_handlers.append(
            FakeResponse(200, {"data": {"task_id": "task_delay_1", "status": "submitting", "progress": 0}})
        )
        session.get_handlers.append(
            FakeResponse(
                200,
                {
                    "task_id": "task_delay_1",
                    "status": "processing",
                    "progress": 40,
                    "attention": {"code": "generation_delayed", "message": "Queue busy"},
                },
            )
        )
        session.get_handlers.append(
            FakeResponse(200, {"task_id": "task_delay_1", "status": "succeeded", "progress": 100})
        )
        cfg = client_mod.ScenepondConnectionConfig(api_key="sk-test", poll_interval_sec=0.01)
        client = client_mod.ScenepondClient(cfg, session=session)  # type: ignore[arg-type]
        with patch("time.sleep", return_value=None):
            final = client.wait_for_task("task_delay_1")
        self.assertEqual(final["status"], "succeeded")

    def test_end_to_end_nodes_execution(self) -> None:
        fake_png = make_test_png_bytes((200, 80, 50))
        input_tensor = media_mod.to_image_tensor(
            np.ones((1, 16, 16, 3), dtype=np.float32) * 0.5
        )
        session = FakeSession()

        session.post_handlers.append(
            FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": '```json\n{"image_prompt": "hero bottle on walnut table", "video_prompt": "slow 5s camera orbit", "shot_notes": "9:16 vertical"}\n```'
                            }
                        }
                    ]
                },
            )
        )
        session.post_handlers.append(
            FakeResponse(
                201,
                {
                    "success": True,
                    "data": {
                        "id": "img_123e4567-e89b-42d3-a456-426614174000",
                        "reference": "scenepond-input://123e4567-e89b-42d3-a456-426614174000",
                        "expires_at": 4102444800,
                    },
                },
            )
        )
        session.post_handlers.append(
            FakeResponse(
                202,
                {"task_id": "task_img_01", "status": "queued", "progress": 0},
            )
        )
        session.get_handlers.append(
            FakeResponse(
                200,
                {"task_id": "task_img_01", "status": "succeeded", "progress": 100},
            )
        )
        session.get_handlers.append(
            FakeResponse(
                200,
                {
                    "task_id": "task_img_01",
                    "artifacts": [
                        {
                            "key": "image_0",
                            "type": "image",
                            "mime_type": "image/png",
                            "content_url": "https://open.scenepond.ai/v1/tasks/task_img_01/artifacts/image_0/content?access=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopq",
                        }
                    ],
                },
            )
        )
        session.get_handlers.append(FakeResponse(200, content=fake_png))

        with tempfile.TemporaryDirectory() as tmpdir:
            out_sub = Path(tmpdir) / "scenepond"
            out_sub.mkdir()
            orig_client_cls = nodes_mod.ScenepondClient

            def patched_client(cfg: Any) -> Any:
                return orig_client_cls(cfg, session=session)  # type: ignore[arg-type]

            with (
                patch.object(nodes_mod, "ScenepondClient", side_effect=patched_client),
                patch.object(nodes_mod, "get_output_subfolder", return_value=(out_sub, "scenepond")),
            ):
                cfg_node = nodes_mod.ScenepondConfigNode()
                (cfg,) = cfg_node.create_config("sk-live-test", 50000, 1.0, 60)
                self.assertEqual(cfg.base_url, "https://open.scenepond.ai")

                director = nodes_mod.ScenepondStoryboardDirectorNode()
                img_p, vid_p, notes = director.direct(
                    "E-Commerce SKU Visual Director",
                    "deepseek-flash",
                    "Amber glass reed diffuser bottle",
                    config=cfg,
                )
                self.assertEqual(img_p, "hero bottle on walnut table")
                self.assertEqual(vid_p, "slow 5s camera orbit")
                self.assertEqual(notes, "9:16 vertical")

                img_node = nodes_mod.ScenepondImageGenerateEditNode()
                out_tensor, out_url, out_tid = img_node.generate_image(
                    "google/nano-banana-3/text-to-image",
                    img_p,
                    "1K",
                    "9:16",
                    reference_images=input_tensor,
                    config=cfg,
                )
                self.assertEqual(out_tid, "task_img_01")
                self.assertIn("access=", out_url)
                arr = media_mod.to_numpy_bhwc(out_tensor)
                self.assertEqual(arr.shape, (1, 32, 32, 3))

    def test_comfyui_example_workflows_are_valid_english_graphs(self) -> None:
        examples_dir = Path(__file__).resolve().parents[1] / "examples"
        json_files = sorted(examples_dir.glob("*.json"))
        self.assertEqual(len(json_files), 3)

        builtin_nodes = {"LoadImage", "SaveImage", "PreviewImage"}
        known_nodes = set(comfy_pkg.NODE_CLASS_MAPPINGS.keys()) | builtin_nodes

        for wf_path in json_files:
            raw_text = wf_path.read_text(encoding="utf-8")
            self.assertIsNone(
                CJK_PATTERN.search(raw_text),
                f"Example workflow {wf_path.name} must use English UI titles and widget defaults",
            )
            wf = json.loads(raw_text)
            nodes_by_id = {n["id"]: n for n in wf["nodes"]}
            self.assertEqual(len(nodes_by_id), len(wf["nodes"]), f"Duplicate node ID in {wf_path.name}")
            for node in wf["nodes"]:
                self.assertIn(node["type"], known_nodes, f"Unknown node type {node['type']} in {wf_path.name}")
                if node["type"] == "ScenepondConfig":
                    self.assertEqual(
                        len(node.get("widgets_values", [])),
                        4,
                        f"ScenepondConfig in {wf_path.name} must have 4 widgets (no base_url)",
                    )

            for link in wf["links"]:
                link_id, src_id, src_slot, dst_id, dst_slot, link_type = link
                self.assertIn(src_id, nodes_by_id, f"Broken link {link_id} src in {wf_path.name}")
                self.assertIn(dst_id, nodes_by_id, f"Broken link {link_id} dst in {wf_path.name}")
                src_outputs = nodes_by_id[src_id].get("outputs", [])
                dst_inputs = nodes_by_id[dst_id].get("inputs", [])
                self.assertLess(src_slot, len(src_outputs), f"Invalid src_slot in {wf_path.name}")
                self.assertLess(dst_slot, len(dst_inputs), f"Invalid dst_slot in {wf_path.name}")
                self.assertEqual(src_outputs[src_slot]["type"], link_type)
                self.assertEqual(dst_inputs[dst_slot]["type"], link_type)


    def test_config_repr_hides_api_key_and_node_omits_ambient_key(self) -> None:
        secret = "sk-super-secret-value-12345"
        cfg = client_mod.ScenepondConnectionConfig(api_key=secret)
        self.assertNotIn(secret, repr(cfg))
        self.assertNotIn(secret, str(cfg))

        with patch.dict(os.environ, {"SCENEPOND_API_KEY": secret}, clear=False):
            cfg_node = nodes_mod.ScenepondConfigNode()
            (graph_cfg,) = cfg_node.create_config("", 50000, 2.0, 120)
            self.assertEqual(graph_cfg.api_key, "")
            self.assertNotIn(secret, repr(graph_cfg))
            resolved = client_mod.resolve_connection_config(config=graph_cfg)
            self.assertEqual(resolved.api_key, secret)
            self.assertNotIn(secret, repr(resolved))

if __name__ == "__main__":
    unittest.main()
