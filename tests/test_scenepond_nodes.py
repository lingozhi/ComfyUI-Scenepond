from __future__ import annotations

import io
import json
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


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: dict[str, Any] | None = None,
        content: bytes = b"",
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.text = json.dumps(json_data) if json_data is not None else content.decode("utf-8", errors="ignore")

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
        import os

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

        # Verify strict single multipart file field named 'file' and no extra data fields
        first_call = session.calls[0]
        self.assertEqual(set(first_call["files"].keys()), {"file"})
        self.assertNotIn("data", first_call)

        # Different API key must NOT reuse account A's private scenepond-input:// reference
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

    def test_signed_artifact_download_omits_authorization_header(self) -> None:
        session = FakeSession()
        session.get_handlers.append(FakeResponse(200, content=b"FAKE_MP4_BYTES"))
        session.get_handlers.append(FakeResponse(200, content=b"AUTH_MP4_BYTES"))

        cfg = client_mod.ScenepondConnectionConfig(api_key="sk-secret-token")
        client = client_mod.ScenepondClient(cfg, session=session)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as tmpdir:
            signed_url = (
                "https://open.scenepond.ai/v1/tasks/task_1/artifacts/video/content"
                "?access=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopq"
            )
            p1 = client.download_artifact(signed_url, Path(tmpdir) / "signed.mp4")
            self.assertEqual(p1.read_bytes(), b"FAKE_MP4_BYTES")
            self.assertNotIn(
                "Authorization",
                session.calls[0]["headers"],
                "Signed ?access= URLs must NOT send Authorization so 307 media-edge redirect works safely",
            )

            unsigned_url = "https://open.scenepond.ai/v1/tasks/task_1/artifacts/video/content"
            p2 = client.download_artifact(unsigned_url, Path(tmpdir) / "unsigned.mp4")
            self.assertEqual(p2.read_bytes(), b"AUTH_MP4_BYTES")
            self.assertEqual(
                session.calls[1]["headers"].get("Authorization"),
                "Bearer sk-secret-token",
            )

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

        # 6. Live /api/pricing schema adaptation (e.g. Dreamina Canvas const generate_audio=True + image_urls)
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
        # 1) /api/pricing discovery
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

        # 2) Polling across submitting -> processing (with generation_delayed attention) -> succeeded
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

        # 1) Storyboard Director chat completion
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
        # 2) Image Edit node: upload local image -> submit task -> poll -> artifacts -> download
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
                (cfg,) = cfg_node.create_config("sk-live-test", "https://open.scenepond.ai/v1", 50000, 1.0, 60)
                self.assertEqual(cfg.base_url, "https://open.scenepond.ai")

                director = nodes_mod.ScenepondStoryboardDirectorNode()
                img_p, vid_p, notes = director.direct(
                    "电商卖点视觉导演 (E-Commerce SKU Visual Director)",
                    "deepseek-flash",
                    "香薰蜡烛",
                    config=cfg,
                )
                self.assertEqual(img_p, "hero bottle on walnut table")
                self.assertEqual(vid_p, "slow 5s camera orbit")
                self.assertEqual(notes, "9:16 vertical")

                img_node = nodes_mod.ScenepondImageGenerateEditNode()
                # Pass text-to-image model WITH reference_images -> auto-switches to /edit!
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

    def test_comfyui_example_workflows_are_valid_graphs(self) -> None:
        examples_dir = Path(__file__).resolve().parents[1] / "examples"
        json_files = sorted(examples_dir.glob("*.json"))
        self.assertEqual(len(json_files), 3)

        builtin_nodes = {"LoadImage", "SaveImage", "PreviewImage"}
        known_nodes = set(comfy_pkg.NODE_CLASS_MAPPINGS.keys()) | builtin_nodes

        for wf_path in json_files:
            wf = json.loads(wf_path.read_text(encoding="utf-8"))
            nodes_by_id = {n["id"]: n for n in wf["nodes"]}
            self.assertEqual(len(nodes_by_id), len(wf["nodes"]), f"Duplicate node ID in {wf_path.name}")
            for node in wf["nodes"]:
                self.assertIn(node["type"], known_nodes, f"Unknown node type {node['type']} in {wf_path.name}")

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


if __name__ == "__main__":
    unittest.main()
