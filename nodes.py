from __future__ import annotations

import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any

from .media_utils import (
    extract_video_preview_and_last_frame,
    image_tensor_to_png_bytes_list,
    load_image_files_as_tensor,
)
from .scenepond_client import (
    DEFAULT_BASE_URL,
    ScenepondAPIError,
    ScenepondClient,
    ScenepondConnectionConfig,
    fetch_live_pricing_schemas,
    resolve_connection_config,
)

try:
    import folder_paths  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    folder_paths = None  # type: ignore[assignment]

try:
    import comfy.model_management  # type: ignore[import-not-found]
    import comfy.utils  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    comfy = None  # type: ignore[assignment]


# Curated flagship order aligned with https://open.scenepond.ai production recommendations:
# 1) scenepond-js/seedance-2.5/* (高性价比稳定主力 $0.0471/s 720P + 原生音画)
# 2) alibaba/happywan-jh/* (超低价 45s 一镜到底 + 原生口型同步 $0.0188/s 480P, $0.0414/s 720P)
# 3) scenepond-js/seedance-2.5-flash/* (极速分镜草稿)
# 4) bytedance/seedance-2.5/* & alibaba/happywan* (旗舰标准高优队列)
TEXT_TO_VIDEO_MODELS = [
    "scenepond-js/seedance-2.5/text-to-video",
    "alibaba/happywan-jh/text-to-video",
    "scenepond-js/seedance-2.5-flash/text-to-video",
    "bytedance/seedance-2.5/text-to-video",
    "alibaba/happywan/text-to-video",
    "alibaba/happywan-prime/text-to-video",
    "scenepond-ms/seedance-2.5",
    "scenepond-ms/seedance-2.5-flash",
    "alibaba/wan-3.0/text-to-video",
    "scenepond-js/seedance-2.0/text-to-video",
    "bytedance/seedance-2.0/text-to-video",
    "bytedance/seedance-2.0-mini/text-to-video",
    "minimax/h3-max/text-to-video",
    "minimax/h3-max-turbo/text-to-video",
    "minimax/h3/text-to-video",
    "lightricks/ltx-2.5/text-to-video/fast",
    "lightricks/ltx-2.5/text-to-video/pro",
    "google/gemini-omni-flash/v1.2/text-to-video",
    "sand-ai/magi-2/text-to-video",
]

IMAGE_TO_VIDEO_MODELS = [
    "scenepond-js/seedance-2.5/image-to-video",
    "alibaba/happywan-jh/image-to-video",
    "scenepond-js/seedance-2.5-flash/image-to-video",
    "bytedance/seedance-2.5/image-to-video",
    "alibaba/happywan/image-to-video",
    "alibaba/happywan-prime/image-to-video",
    "scenepond-ms/seedance-2.5",
    "scenepond-ms/seedance-2.5-flash",
    "alibaba/wan-3.0/image-to-video",
    "scenepond-js/seedance-2.0/image-to-video",
    "bytedance/seedance-2.0/image-to-video",
    "bytedance/seedance-2.0-mini/image-to-video",
    "minimax/h3-max/image-to-video",
    "minimax/h3-max-turbo/image-to-video",
    "minimax/h3/image-to-video",
    "lightricks/ltx-2.5/image-to-video/fast",
    "lightricks/ltx-2.5/image-to-video/pro",
    "google/gemini-omni-flash/v1.2/image-to-video",
    "sand-ai/magi-2/image-to-video",
]

REFERENCE_TO_VIDEO_MODELS = [
    "scenepond-js/seedance-2.5/reference-to-video",
    "alibaba/happywan-jh/reference-to-video",
    "scenepond-js/seedance-2.5-flash/reference-to-video",
    "bytedance/seedance-2.5/reference-to-video",
    "alibaba/happywan/reference-to-video",
    "alibaba/happywan-prime/reference-to-video",
    "scenepond-ms/seedance-2.5",
    "scenepond-ms/seedance-2.5-flash",
    "alibaba/wan-3.0/reference-to-video",
    "scenepond-js/seedance-2.0/reference-to-video",
    "bytedance/seedance-2.0/reference-to-video",
    "bytedance/seedance-2.0-mini/reference-to-video",
    "google/gemini-omni-flash/v1.2/reference-to-video",
    "sand-ai/magi-2/reference-to-video",
]

VIDEO_EDIT_MODELS = [
    "bytedance/seedance-2.5/video-edit",
]

IMAGE_MODELS = [
    "bytedance/seedream/v5.5/text-to-image",
    "bytedance/seedream/v5.5/edit",
    "google/nano-banana-3/text-to-image",
    "google/nano-banana-3/edit",
    "openai/gpt-image-2.6/flare/text-to-image",
    "openai/gpt-image-2.6/flare/edit",
    "openai/gpt-image-2.6/sunburst/text-to-image",
    "openai/gpt-image-2.6/sunburst/edit",
    "xai/grok-imagine-image/v2.0/text-to-image",
    "xai/grok-imagine-image/v2.0/edit",
    "openai/gpt-image-2.5/flare/text-to-image",
    "openai/gpt-image-2.5/flare/edit",
    "recraft/v4.1/flash/text-to-image",
]

CHAT_MODELS = [
    "deepseek-flash",
    "deepseek-v4-pro",
    "gpt-6-sol",
    "gpt-6.1-sol",
    "gpt-6-luna",
    "gpt-6-astra",
]

DIRECTOR_PRESETS = {
    "漫剧分镜导演 (Comic/Short-Drama Shot Director)": (
        "你是资深 AI 漫剧与短剧分镜导演。请将用户输入的剧情/台词转化为单个高一致性镜头的 JSON（严格只输出合法 JSON 对象，不含 Markdown 代码块），字段为：\n"
        '1. "image_prompt": 用于生成该镜头首帧关键帧的详细画面描述（包含人物外貌锚点、服装细节、景别、机位角度、光影色调、环境细节，不含时间推移词汇）；\n'
        '2. "video_prompt": 用于图生视频的动态镜头描述（包含镜头运动如缓慢推轨/环绕、人物微表情与口型对白动作节奏、光影流动、原生环境音效与人声氛围）；\n'
        '3. "shot_notes": 中文导演备注（建议画幅、建议时长如 5s 或 HappyWan 15~45s 长对白一镜到底）。'
    ),
    "电商卖点视觉导演 (E-Commerce SKU Visual Director)": (
        "你是高转化电商主图与短视频视觉导演。请根据用户提供的商品名称、卖点与投放平台，严格只输出合法 JSON 对象（不含 Markdown 代码块），字段为：\n"
        '1. "image_prompt": 用于白底商品图换场景精修的提示词（必须强调 100% 保持原商品几何轮廓、包装标签文字与材质纹理不变，构建高级真实商业布光与生活化场景）；\n'
        '2. "video_prompt": 用于 5 秒电商主图视频的动态运镜提示词（如微距缓慢环绕推进、高光扫过材质表面、背景柔和景深微动，严禁商品变形）；\n'
        '3. "shot_notes": 提炼 3 条高转化详情页短卖点文案。'
    ),
    "自定义系统提示词 (Custom System Prompt)": "",
}


def merge_dynamic_models(curated: list[str], suffix_filter: tuple[str, ...]) -> list[str]:
    """Optionally appends newly published scenepond-task models from GET /api/pricing when online."""
    if os.environ.get("SCENEPOND_DISABLE_DYNAMIC_CATALOG") == "1":
        return list(curated)
    base_url = os.environ.get("SCENEPOND_BASE_URL", DEFAULT_BASE_URL)
    live = fetch_live_pricing_schemas(base_url, timeout_sec=1.5)
    if not live:
        return list(curated)
    merged = list(curated)
    seen = set(merged)
    for model_name in sorted(live.keys()):
        if model_name not in seen and model_name.endswith(suffix_filter):
            merged.append(model_name)
            seen.add(model_name)
    return merged


def get_output_subfolder() -> tuple[Path, str]:
    subfolder = "scenepond"
    if folder_paths is not None:
        base = Path(folder_paths.get_output_directory())
    else:
        base = Path(__file__).resolve().parent / "output"
    target = base / subfolder
    target.mkdir(parents=True, exist_ok=True)
    return target, subfolder


def parse_url_lines(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    parts = re.split(r"[\r\n,]+", raw.strip())
    return [item.strip() for item in parts if item.strip()]


def parse_extra_parameters(extra_json: str) -> dict[str, Any]:
    cleaned = (extra_json or "").strip()
    if not cleaned or cleaned == "{}":
        return {}
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"extra_parameters_json 不是合法的 JSON 对象: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError('extra_parameters_json 必须是 JSON 对象，例如 {"seed": 42}')
    return parsed


def build_video_parameters(
    model_id: str,
    *,
    prompt: str,
    resolution: str,
    aspect_ratio: str,
    duration: int,
    generate_audio: bool,
    seed: int = -1,
    first_frame_ref: str = "",
    last_frame_ref: str = "",
    image_refs: list[str] | None = None,
    video_refs: list[str] | None = None,
    audio_refs: list[str] | None = None,
    source_video_url: str = "",
    live_schema: dict[str, Any] | None = None,
    extra_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Adapts studio UI controls to each Scenepond model family & live /api/pricing JSON Schema."""
    params: dict[str, Any] = {}
    if prompt.strip():
        params["prompt"] = prompt.strip()

    live_props = (
        live_schema.get("properties")
        if isinstance(live_schema, dict) and isinstance(live_schema.get("properties"), dict)
        else None
    )

    is_wan3 = model_id.startswith("alibaba/wan-3.0")
    is_minimax = model_id.startswith("minimax/h3")
    is_minimax_fal = model_id.startswith("minimax/h3-max")
    is_magi2 = model_id.startswith("sand-ai/magi-2/")
    is_ltx = model_id.startswith("lightricks/ltx-2.5/")
    is_cs = model_id.startswith("scenepond-cs/")
    is_js = model_id.startswith("scenepond-js/") or model_id.startswith("scenepond-jm/")
    is_ms = model_id.startswith("scenepond-ms/")
    is_happywan = "happywan" in model_id
    is_happywan_jh = model_id.startswith("alibaba/happywan-jh/")
    is_video_edit = model_id.endswith("/video-edit")

    if resolution and resolution != "auto":
        if is_magi2 or is_ltx:
            params["resolution"] = "1080p" if (is_magi2 or resolution.lower() == "480p") else resolution
        elif is_minimax:
            if model_id.startswith("minimax/h3/"):
                res_map = {"480p": "480P", "720p": "768P", "1080p": "2K", "4k": "4K"}
            else:
                res_map = {"480p": "480P", "720p": "768P", "1080p": "1080P", "4k": "1080P"}
            params["resolution"] = res_map.get(resolution.lower(), resolution.upper())
        elif is_ms and resolution.lower() == "4k":
            params["resolution"] = "4K"
        elif "seedance-2.5-flash" in model_id and resolution.lower() in ("1080p", "4k"):
            params["resolution"] = "720p"
        elif "seedance-2.0-mini" in model_id and resolution.lower() in ("1080p", "4k"):
            params["resolution"] = "720p"
        else:
            params["resolution"] = resolution

    if not is_video_edit and aspect_ratio and aspect_ratio != "auto":
        if is_minimax and model_id.endswith("/image-to-video"):
            # MiniMax image-to-video derives aspect ratio directly from input frame
            pass
        elif aspect_ratio == "adaptive" and (is_js or is_happywan_jh or is_minimax or is_magi2 or is_ltx):
            pass
        elif live_props is not None and "aspect_ratio" not in live_props:
            pass
        else:
            params["aspect_ratio"] = aspect_ratio

    if not is_video_edit and duration > 0:
        if is_ltx:
            allowed = [6, 8, 10] if model_id.endswith("/pro") else [6, 8, 10, 12, 14, 16, 18, 20]
            params["duration"] = min(allowed, key=lambda x: abs(x - int(duration)))
        else:
            max_dur = 45 if is_happywan else 30
            if "seedance-2.0" in model_id or is_minimax:
                max_dur = 15
            params["duration"] = min(max(4, int(duration)) if not is_wan3 else int(duration), max_dur)

    # Audio flag adaptation: honor live /api/pricing schema if fetched, else use exact route rules
    if live_props is not None:
        if "generate_audio" in live_props:
            ga_rule = live_props["generate_audio"]
            if isinstance(ga_rule, dict) and ga_rule.get("const") is True:
                params["generate_audio"] = True
            else:
                params["generate_audio"] = bool(generate_audio)
        elif "audio" in live_props:
            params["audio"] = bool(generate_audio)
    else:
        if is_wan3:
            params["audio"] = bool(generate_audio)
        elif is_cs or is_js or is_ms or is_happywan_jh or is_minimax:
            # Audio is generated by default on JS/CS/MS/HappyWan-JH routes
            pass
        elif (
            model_id.startswith("bytedance/seedance-")
            or model_id.startswith("alibaba/happywan")
            or is_magi2
            or is_ltx
        ):
            params["generate_audio"] = bool(generate_audio)

    if is_minimax_fal and "prompt_expansion_mode" not in (extra_params or {}):
        params["prompt_expansion_mode"] = "balanced"

    if seed >= 0:
        if (live_props is not None and "seed" in live_props) or is_wan3 or is_minimax_fal:
            params["seed"] = int(seed)

    # First / last frame adaptation across Wan 3.0, Seedance JS/CS/Standard, MS, and HappyWan
    if first_frame_ref:
        if model_id == "scenepond-ms/seedance-2.5-flash" or model_id == "scenepond-ms/seedance-2.0":
            params["image_urls"] = [first_frame_ref, last_frame_ref] if last_frame_ref else [first_frame_ref]
        elif live_props is not None:
            if "start_image_url" in live_props and "image_url" not in live_props:
                params["start_image_url"] = first_frame_ref
                if last_frame_ref and "end_image_url" in live_props:
                    params["end_image_url"] = last_frame_ref
            elif "image_urls" in live_props and "image_url" not in live_props:
                params["image_urls"] = [first_frame_ref, last_frame_ref] if last_frame_ref else [first_frame_ref]
            else:
                params["image_url"] = first_frame_ref
                if last_frame_ref and "end_image_url" in live_props:
                    params["end_image_url"] = last_frame_ref
        elif is_wan3:
            params["start_image_url"] = first_frame_ref
            if last_frame_ref:
                params["end_image_url"] = last_frame_ref
        elif is_js and not last_frame_ref:
            # Playbook Section 三 recommendation: scenepond-js/*/image-to-video accepts image_urls: ["scenepond-input://..."]
            # while CapCut fallback accepts image_url; when no live_props, image_url works across CapCut, Dreamina Canvas, and Quetoken.
            params["image_url"] = first_frame_ref
        else:
            params["image_url"] = first_frame_ref
            if last_frame_ref:
                params["end_image_url"] = last_frame_ref

    if source_video_url:
        if live_props is not None and "video_url" in live_props:
            params["video_url"] = source_video_url
        elif live_props is not None and "video_urls" in live_props:
            params["video_urls"] = [source_video_url]
        else:
            params["video_url"] = source_video_url

    if image_refs:
        params["image_urls"] = list(image_refs)
    if video_refs:
        params["video_urls"] = list(video_refs)
    if audio_refs:
        params["audio_urls"] = list(audio_refs)

    if extra_params:
        params.update(extra_params)
    return params


def run_and_download_video_task(
    client: ScenepondClient,
    *,
    model_id: str,
    parameters: dict[str, Any],
    max_preview_frames: int = 16,
    existing_task_id: str = "",
) -> dict[str, Any]:
    pbar = comfy.utils.ProgressBar(100) if comfy is not None else None
    last_pct = 0

    def on_progress(pct: int, _status: str, _attention: dict[str, Any] | None) -> None:
        nonlocal last_pct
        if pbar is not None and pct > last_pct:
            pbar.update(pct - last_pct)
            last_pct = pct

    def check_interrupt() -> None:
        if comfy is not None:
            comfy.model_management.throw_exception_if_processing_interrupted()

    if existing_task_id.strip():
        task_id = existing_task_id.strip()
        initial_task = None
    else:
        submitted = client.submit_task(model_id, parameters)
        task_id = str(submitted["task_id"])
        initial_task = submitted

    client.wait_for_task(
        task_id,
        initial_task=initial_task,
        on_progress=on_progress,
        check_interrupt=check_interrupt,
    )
    if pbar is not None and last_pct < 100:
        pbar.update(100 - last_pct)

    artifacts = client.list_artifacts(task_id)
    video_artifacts = [a for a in artifacts if a.get("type") == "video"] or artifacts
    chosen = video_artifacts[0]
    content_url = str(chosen["content_url"])
    mime_type = str(chosen.get("mime_type") or "video/mp4")
    ext = mimetypes.guess_extension(mime_type) or ".mp4"
    if ext not in (".mp4", ".webm", ".mov"):
        ext = ".mp4"

    out_dir, subfolder = get_output_subfolder()
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", task_id)[:64]
    filename = f"{safe_task}_{int(time.time())}{ext}"
    saved_path = client.download_artifact(content_url, out_dir / filename)

    preview_frames, last_frame = extract_video_preview_and_last_frame(
        saved_path, max_preview_frames=max_preview_frames
    )

    ui_videos = [
        {
            "filename": saved_path.name,
            "subfolder": subfolder,
            "type": "output",
            "format": mime_type,
            "task_id": task_id,
        }
    ]
    return {
        "ui": {"scenepond_videos": ui_videos},
        "result": (str(saved_path), preview_frames, last_frame, content_url, task_id),
    }


def upload_tensor_images(client: ScenepondClient, images: Any, prefix: str = "ref") -> list[str]:
    if images is None:
        return []
    png_list = image_tensor_to_png_bytes_list(images)
    refs: list[str] = []
    for idx, png_bytes in enumerate(png_list):
        ref = client.upload_reference_image(png_bytes, filename=f"{prefix}_{idx}.png")
        refs.append(ref)
    return refs


class ScenepondConfigNode:
    """Shared Scenepond connection & quota guard block for studio workflows."""

    CATEGORY = "Scenepond/Studio"
    FUNCTION = "create_config"
    RETURN_TYPES = ("SCENEPOND_CONFIG",)
    RETURN_NAMES = ("config",)

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "api_key": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "placeholder": "sk-... (留空则读取环境变量 SCENEPOND_API_KEY 或 scenepond_config.json)",
                    },
                ),
                "base_url": (
                    "STRING",
                    {"default": DEFAULT_BASE_URL, "multiline": False},
                ),
                "max_reservation_quota": (
                    "INT",
                    {
                        "default": 0,
                        "min": 0,
                        "max": 2147483647,
                        "step": 1000,
                        "tooltip": "单次任务最大预扣额度熔断保护（0 表示不限制）",
                    },
                ),
                "poll_interval_sec": (
                    "FLOAT",
                    {"default": 4.0, "min": 1.0, "max": 30.0, "step": 0.5},
                ),
                "timeout_sec": (
                    "INT",
                    {"default": 900, "min": 30, "max": 3600, "step": 30},
                ),
            }
        }

    def create_config(
        self,
        api_key: str,
        base_url: str,
        max_reservation_quota: int,
        poll_interval_sec: float,
        timeout_sec: int,
    ) -> tuple[ScenepondConnectionConfig]:
        cfg = resolve_connection_config(
            api_key=api_key,
            base_url=base_url,
            max_reservation=max_reservation_quota,
            poll_interval_sec=poll_interval_sec,
            timeout_sec=float(timeout_sec),
        )
        return (cfg,)


class ScenepondTextToVideoNode:
    """Zero-code Text-to-Video node supporting Seedance 2.5 JS ($0.0471/s) & HappyWan 45s one-take ($0.0188/s)."""

    CATEGORY = "Scenepond/Video"
    FUNCTION = "generate"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING", "IMAGE", "IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("video_path", "preview_frames", "last_frame", "video_url", "task_id")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        models = merge_dynamic_models(TEXT_TO_VIDEO_MODELS, ("/text-to-video",))
        return {
            "required": {
                "model": (models, {"default": models[0]}),
                "prompt": (
                    "STRING",
                    {
                        "default": "雨夜赛博霓虹便利店门口，穿黑色风衣的年轻女主缓缓回头，眼神坚定，电影级浅景深，柔和雨滴反光与原生环境雨声。",
                        "multiline": True,
                    },
                ),
                "aspect_ratio": (
                    ["9:16", "16:9", "1:1", "4:3", "3:4", "21:9", "adaptive"],
                    {"default": "9:16"},
                ),
                "resolution": (
                    ["720p", "480p", "1080p", "4k"],
                    {"default": "720p"},
                ),
                "duration": (
                    "INT",
                    {
                        "default": 5,
                        "min": 2,
                        "max": 45,
                        "step": 1,
                        "tooltip": "Seedance 2.5 支持 4~30s；HappyWan 支持最长 45s 一镜到底+原生口型同步",
                    },
                ),
                "generate_audio": ("BOOLEAN", {"default": True}),
            },
            "optional": {
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": "", "placeholder": "可选：直接填入 Scenepond API Key"}),
                "custom_model_id": (
                    "STRING",
                    {"default": "", "placeholder": "可选：覆盖模型 ID（填写后优先于下拉框）"},
                ),
                "seed": ("INT", {"default": -1, "min": -1, "max": 2147483647}),
                "preview_frame_count": ("INT", {"default": 16, "min": 1, "max": 64}),
                "extra_parameters_json": ("STRING", {"default": "{}"}),
            },
        }

    def generate(
        self,
        model: str,
        prompt: str,
        aspect_ratio: str,
        resolution: str,
        duration: int,
        generate_audio: bool,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
        custom_model_id: str = "",
        seed: int = -1,
        preview_frame_count: int = 16,
        extra_parameters_json: str = "{}",
    ) -> dict[str, Any]:
        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)
        chosen_model = custom_model_id.strip() or model
        params = build_video_parameters(
            chosen_model,
            prompt=prompt,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            duration=duration,
            generate_audio=generate_audio,
            seed=seed,
            live_schema=client.get_model_schema(chosen_model),
            extra_params=parse_extra_parameters(extra_parameters_json),
        )
        return run_and_download_video_task(
            client,
            model_id=chosen_model,
            parameters=params,
            max_preview_frames=preview_frame_count,
        )


class ScenepondImageToVideoNode:
    """First/Last Frame Video node for comic-drama shot chaining & e-commerce SKU hero videos."""

    CATEGORY = "Scenepond/Video"
    FUNCTION = "generate"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING", "IMAGE", "IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("video_path", "preview_frames", "last_frame", "video_url", "task_id")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        models = merge_dynamic_models(IMAGE_TO_VIDEO_MODELS, ("/image-to-video",))
        return {
            "required": {
                "model": (models, {"default": models[0]}),
                "prompt": (
                    "STRING",
                    {
                        "default": "镜头围绕主体轻微环绕推进，光影自然流动，动作流畅连贯，保持人物与商品主体细节稳定不变形。",
                        "multiline": True,
                    },
                ),
                "aspect_ratio": (
                    ["9:16", "16:9", "1:1", "4:3", "3:4", "21:9", "adaptive"],
                    {"default": "9:16"},
                ),
                "resolution": (
                    ["720p", "480p", "1080p", "4k"],
                    {"default": "720p"},
                ),
                "duration": (
                    "INT",
                    {"default": 5, "min": 2, "max": 45, "step": 1},
                ),
                "generate_audio": ("BOOLEAN", {"default": True}),
            },
            "optional": {
                "first_frame": ("IMAGE",),
                "last_frame": ("IMAGE",),
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": "", "placeholder": "可选：直接填入 Scenepond API Key"}),
                "first_frame_url": (
                    "STRING",
                    {"default": "", "placeholder": "可选：首帧图片公网 URL 或 scenepond-input://..."},
                ),
                "last_frame_url": (
                    "STRING",
                    {"default": "", "placeholder": "可选：尾帧图片公网 URL（首尾帧控场过渡）"},
                ),
                "custom_model_id": ("STRING", {"default": ""}),
                "seed": ("INT", {"default": -1, "min": -1, "max": 2147483647}),
                "preview_frame_count": ("INT", {"default": 16, "min": 1, "max": 64}),
                "extra_parameters_json": ("STRING", {"default": "{}"}),
            },
        }

    def generate(
        self,
        model: str,
        prompt: str,
        aspect_ratio: str,
        resolution: str,
        duration: int,
        generate_audio: bool,
        first_frame: Any = None,
        last_frame: Any = None,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
        first_frame_url: str = "",
        last_frame_url: str = "",
        custom_model_id: str = "",
        seed: int = -1,
        preview_frame_count: int = 16,
        extra_parameters_json: str = "{}",
    ) -> dict[str, Any]:
        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)

        start_ref = first_frame_url.strip()
        if first_frame is not None and not start_ref:
            uploaded = upload_tensor_images(client, first_frame, prefix="first_frame")
            if uploaded:
                start_ref = uploaded[0]
        if not start_ref:
            raise ScenepondAPIError(
                "图生视频需要提供首帧图像：请连接 first_frame 图像输入，或填写 first_frame_url。"
            )

        end_ref = last_frame_url.strip()
        if last_frame is not None and not end_ref:
            uploaded_end = upload_tensor_images(client, last_frame, prefix="last_frame")
            if uploaded_end:
                end_ref = uploaded_end[0]

        chosen_model = custom_model_id.strip() or model
        params = build_video_parameters(
            chosen_model,
            prompt=prompt,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            duration=duration,
            generate_audio=generate_audio,
            seed=seed,
            first_frame_ref=start_ref,
            last_frame_ref=end_ref,
            live_schema=client.get_model_schema(chosen_model),
            extra_params=parse_extra_parameters(extra_parameters_json),
        )
        return run_and_download_video_task(
            client,
            model_id=chosen_model,
            parameters=params,
            max_preview_frames=preview_frame_count,
        )


class ScenepondReferenceToVideoNode:
    """Multi-character & multimodal reference-to-video node (character sheets + motion video + voice audio)."""

    CATEGORY = "Scenepond/Video"
    FUNCTION = "generate"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING", "IMAGE", "IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("video_path", "preview_frames", "last_frame", "video_url", "task_id")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        models = merge_dynamic_models(REFERENCE_TO_VIDEO_MODELS, ("/reference-to-video",))
        return {
            "required": {
                "model": (models, {"default": models[0]}),
                "prompt": (
                    "STRING",
                    {
                        "default": "图1主角与图2配角在图3场景中对视交谈，保持角色五官与服饰跨镜头完全一致，电影级双人中景运镜。",
                        "multiline": True,
                    },
                ),
                "aspect_ratio": (
                    ["9:16", "16:9", "1:1", "4:3", "3:4", "21:9"],
                    {"default": "9:16"},
                ),
                "resolution": (
                    ["720p", "480p", "1080p", "4k"],
                    {"default": "720p"},
                ),
                "duration": (
                    "INT",
                    {"default": 5, "min": 2, "max": 45, "step": 1},
                ),
                "generate_audio": ("BOOLEAN", {"default": True}),
            },
            "optional": {
                "character_ref_1": ("IMAGE",),
                "character_ref_2": ("IMAGE",),
                "scene_or_prop_ref": ("IMAGE",),
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": ""}),
                "extra_image_urls": (
                    "STRING",
                    {"default": "", "multiline": True, "placeholder": "可选：更多参考图片 URL（每行一个）"},
                ),
                "reference_video_urls": (
                    "STRING",
                    {"default": "", "multiline": True, "placeholder": "可选：参考动作/运镜视频 HTTPS URL（每行一个）"},
                ),
                "reference_audio_urls": (
                    "STRING",
                    {"default": "", "multiline": True, "placeholder": "可选：参考配音/音效 HTTPS URL（每行一个）"},
                ),
                "custom_model_id": ("STRING", {"default": ""}),
                "preview_frame_count": ("INT", {"default": 16, "min": 1, "max": 64}),
                "extra_parameters_json": ("STRING", {"default": "{}"}),
            },
        }

    def generate(
        self,
        model: str,
        prompt: str,
        aspect_ratio: str,
        resolution: str,
        duration: int,
        generate_audio: bool,
        character_ref_1: Any = None,
        character_ref_2: Any = None,
        scene_or_prop_ref: Any = None,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
        extra_image_urls: str = "",
        reference_video_urls: str = "",
        reference_audio_urls: str = "",
        custom_model_id: str = "",
        preview_frame_count: int = 16,
        extra_parameters_json: str = "{}",
    ) -> dict[str, Any]:
        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)

        image_refs: list[str] = []
        for idx, tensor in enumerate((character_ref_1, character_ref_2, scene_or_prop_ref), start=1):
            if tensor is not None:
                image_refs.extend(upload_tensor_images(client, tensor, prefix=f"ref_{idx}"))
        image_refs.extend(parse_url_lines(extra_image_urls))

        video_refs = parse_url_lines(reference_video_urls)
        audio_refs = parse_url_lines(reference_audio_urls)

        if not image_refs and not video_refs and not audio_refs:
            raise ScenepondAPIError(
                "多模态参考生视频至少需要输入一个参考素材（角色参考图、参考视频 URL 或参考音频 URL）。"
            )

        chosen_model = custom_model_id.strip() or model
        params = build_video_parameters(
            chosen_model,
            prompt=prompt,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            duration=duration,
            generate_audio=generate_audio,
            image_refs=image_refs or None,
            video_refs=video_refs or None,
            audio_refs=audio_refs or None,
            live_schema=client.get_model_schema(chosen_model),
            extra_params=parse_extra_parameters(extra_parameters_json),
        )
        return run_and_download_video_task(
            client,
            model_id=chosen_model,
            parameters=params,
            max_preview_frames=preview_frame_count,
        )


class ScenepondVideoEditNode:
    """Seedance 2.5 Video-to-Video Edit node (restyle, swap character/product, or edit lighting on an existing clip)."""

    CATEGORY = "Scenepond/Video"
    FUNCTION = "edit_video"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING", "IMAGE", "IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("video_path", "preview_frames", "last_frame", "video_url", "task_id")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        models = merge_dynamic_models(VIDEO_EDIT_MODELS, ("/video-edit",))
        return {
            "required": {
                "model": (models, {"default": models[0]}),
                "source_video_url": (
                    "STRING",
                    {"default": "", "placeholder": "待编辑原视频公网 HTTPS URL (4~30s)"},
                ),
                "prompt": (
                    "STRING",
                    {
                        "default": "将画面整体转换为电影级赛博朋克雨夜霓虹光影风格，保持人物动作与镜头轨迹不变。",
                        "multiline": True,
                    },
                ),
                "resolution": (["720p", "480p", "1080p"], {"default": "720p"}),
                "generate_audio": ("BOOLEAN", {"default": True}),
            },
            "optional": {
                "reference_image": ("IMAGE",),
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": ""}),
                "custom_model_id": ("STRING", {"default": ""}),
                "preview_frame_count": ("INT", {"default": 16, "min": 1, "max": 64}),
                "extra_parameters_json": ("STRING", {"default": "{}"}),
            },
        }

    def edit_video(
        self,
        model: str,
        source_video_url: str,
        prompt: str,
        resolution: str,
        generate_audio: bool,
        reference_image: Any = None,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
        custom_model_id: str = "",
        preview_frame_count: int = 16,
        extra_parameters_json: str = "{}",
    ) -> dict[str, Any]:
        if not source_video_url.strip():
            raise ScenepondAPIError("视频编辑需要提供 source_video_url（公网可访问的原视频 HTTPS URL）。")
        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)
        chosen_model = custom_model_id.strip() or model

        image_refs = upload_tensor_images(client, reference_image, prefix="video_edit_ref") if reference_image is not None else []
        params = build_video_parameters(
            chosen_model,
            prompt=prompt,
            resolution=resolution,
            aspect_ratio="auto",
            duration=0,
            generate_audio=generate_audio,
            source_video_url=source_video_url.strip(),
            image_refs=image_refs or None,
            live_schema=client.get_model_schema(chosen_model),
            extra_params=parse_extra_parameters(extra_parameters_json),
        )
        return run_and_download_video_task(
            client,
            model_id=chosen_model,
            parameters=params,
            max_preview_frames=preview_frame_count,
        )


class ScenepondImageGenerateEditNode:
    """Character turnaround keyframe generator & 1K/2K/4K e-commerce SKU scene-swap editor."""

    CATEGORY = "Scenepond/Image"
    FUNCTION = "generate_image"
    OUTPUT_NODE = True
    RETURN_TYPES = ("IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("image", "image_url", "task_id")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        models = merge_dynamic_models(IMAGE_MODELS, ("/text-to-image", "/edit"))
        return {
            "required": {
                "model": (models, {"default": "google/nano-banana-3/edit"}),
                "prompt": (
                    "STRING",
                    {
                        "default": "保持原商品瓶身几何形状与标签文字 100% 清晰不变，放置在阳光洒入的大理石浴室台面上，周围点缀水滴与绿植，商业摄影棚柔光，4K 超清质感。",
                        "multiline": True,
                    },
                ),
                "resolution": (
                    ["1K", "2K", "4K", "auto"],
                    {"default": "1K"},
                ),
                "aspect_ratio": (
                    ["auto", "9:16", "16:9", "1:1", "4:3", "3:4", "4:5", "21:9"],
                    {"default": "auto"},
                ),
            },
            "optional": {
                "reference_images": ("IMAGE",),
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": ""}),
                "reference_image_urls": (
                    "STRING",
                    {"default": "", "multiline": True, "placeholder": "可选：参考图片 URL（每行一个）"},
                ),
                "custom_model_id": ("STRING", {"default": ""}),
                "extra_parameters_json": ("STRING", {"default": "{}"}),
            },
        }

    def generate_image(
        self,
        model: str,
        prompt: str,
        resolution: str,
        aspect_ratio: str,
        reference_images: Any = None,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
        reference_image_urls: str = "",
        custom_model_id: str = "",
        extra_parameters_json: str = "{}",
    ) -> tuple[Any, str, str]:
        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)
        chosen_model = custom_model_id.strip() or model

        image_refs: list[str] = []
        if reference_images is not None:
            image_refs.extend(upload_tensor_images(client, reference_images, prefix="edit_ref"))
        image_refs.extend(parse_url_lines(reference_image_urls))

        is_edit = chosen_model.endswith("/edit")
        if image_refs and chosen_model.endswith("/text-to-image"):
            candidate_edit = chosen_model[: -len("/text-to-image")] + "/edit"
            if candidate_edit in IMAGE_MODELS:
                chosen_model = candidate_edit
                is_edit = True
        elif not image_refs and is_edit:
            candidate_t2i = chosen_model[: -len("/edit")] + "/text-to-image"
            if candidate_t2i in IMAGE_MODELS:
                chosen_model = candidate_t2i
                is_edit = False
            else:
                raise ScenepondAPIError(
                    f"图像编辑模型 {chosen_model} 需要输入参考图（连接 reference_images 或填写 reference_image_urls）。"
                )

        params: dict[str, Any] = {"prompt": prompt.strip()}
        if is_edit and image_refs:
            params["image_urls"] = image_refs

        if chosen_model.startswith("bytedance/seedream/") or chosen_model.startswith("google/nano-banana-3/"):
            if resolution != "auto":
                if chosen_model.startswith("bytedance/seedream/") and resolution == "4K":
                    params["resolution"] = "2K"
                else:
                    params["resolution"] = resolution
            if aspect_ratio != "auto":
                params["aspect_ratio"] = aspect_ratio
        elif chosen_model.startswith("openai/gpt-image-2.6/"):
            if resolution == "4K":
                params["image_size"] = "auto_4K"
            elif resolution == "2K":
                params["image_size"] = "auto_2K"

        params.update(parse_extra_parameters(extra_parameters_json))

        pbar = comfy.utils.ProgressBar(100) if comfy is not None else None
        last_pct = 0

        def on_progress(pct: int, _status: str, _attention: dict[str, Any] | None) -> None:
            nonlocal last_pct
            if pbar is not None and pct > last_pct:
                pbar.update(pct - last_pct)
                last_pct = pct

        def check_interrupt() -> None:
            if comfy is not None:
                comfy.model_management.throw_exception_if_processing_interrupted()

        submitted = client.submit_task(chosen_model, params)
        task_id = str(submitted["task_id"])
        client.wait_for_task(
            task_id,
            initial_task=submitted,
            on_progress=on_progress,
            check_interrupt=check_interrupt,
        )
        if pbar is not None and last_pct < 100:
            pbar.update(100 - last_pct)

        artifacts = client.list_artifacts(task_id)
        image_artifacts = [a for a in artifacts if a.get("type") == "image"] or artifacts
        out_dir, _ = get_output_subfolder()
        safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", task_id)[:64]

        downloaded_paths: list[Path] = []
        first_url = ""
        for idx, artifact in enumerate(image_artifacts):
            c_url = str(artifact["content_url"])
            if not first_url:
                first_url = c_url
            mime = str(artifact.get("mime_type") or "image/png")
            ext = mimetypes.guess_extension(mime) or ".png"
            if ext == ".jpe":
                ext = ".jpg"
            saved = client.download_artifact(c_url, out_dir / f"{safe_task}_{idx}{ext}")
            downloaded_paths.append(saved)

        tensor = load_image_files_as_tensor(downloaded_paths)
        return (tensor, first_url, task_id)


class ScenepondStoryboardDirectorNode:
    """Uses /v1/chat/completions on the same Scenepond balance to write studio-grade image & video prompts."""

    CATEGORY = "Scenepond/Studio"
    FUNCTION = "direct"
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("image_prompt", "video_prompt", "director_notes")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        preset_names = list(DIRECTOR_PRESETS.keys())
        return {
            "required": {
                "preset": (preset_names, {"default": preset_names[0]}),
                "chat_model": (
                    CHAT_MODELS,
                    {
                        "default": CHAT_MODELS[0],
                        "tooltip": "Scenepond 线上已启用的低价对话模型（如 deepseek-flash、deepseek-v4-pro、gpt-6-sol）",
                    },
                ),
                "story_or_sku_brief": (
                    "STRING",
                    {
                        "default": "【第3集·第7镜】女主林晚（银白色短发、黑色机能风夹克）站在暴雨中的天台边缘，举起发光的蓝色怀表，远处城市霓虹闪烁，情绪悲伤但决绝。",
                        "multiline": True,
                    },
                ),
            },
            "optional": {
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": ""}),
                "custom_chat_model": ("STRING", {"default": "", "placeholder": "可选：自定义对话模型 ID"}),
                "custom_system_prompt": ("STRING", {"default": "", "multiline": True}),
                "temperature": ("FLOAT", {"default": 0.35, "min": 0.0, "max": 1.5, "step": 0.05}),
            },
        }

    def direct(
        self,
        preset: str,
        chat_model: str,
        story_or_sku_brief: str,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
        custom_chat_model: str = "",
        custom_system_prompt: str = "",
        temperature: float = 0.35,
    ) -> tuple[str, str, str]:
        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)
        chosen_chat = custom_chat_model.strip() or chat_model

        system_prompt = custom_system_prompt.strip() or DIRECTOR_PRESETS.get(preset, "")
        if not system_prompt:
            system_prompt = DIRECTOR_PRESETS[next(iter(DIRECTOR_PRESETS))]

        raw = client.chat_completion(
            model=chosen_chat,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": story_or_sku_brief.strip()},
            ],
            temperature=temperature,
        )

        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                img_p = str(parsed.get("image_prompt") or story_or_sku_brief).strip()
                vid_p = str(parsed.get("video_prompt") or story_or_sku_brief).strip()
                notes = str(parsed.get("shot_notes") or raw).strip()
                return (img_p, vid_p, notes)
        except json.JSONDecodeError:
            pass
        return (raw, raw, raw)


class ScenepondResumeTaskNode:
    """Fetches or resumes polling an existing Scenepond task_id with zero regeneration risk."""

    CATEGORY = "Scenepond/Studio"
    FUNCTION = "fetch_task"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING", "IMAGE", "IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("media_path", "preview_or_image", "last_frame", "content_url", "task_id")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "task_id": (
                    "STRING",
                    {"default": "", "placeholder": "粘贴已有 task_id（免费取回结果，绝不重复计费）"},
                ),
            },
            "optional": {
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": ""}),
                "preview_frame_count": ("INT", {"default": 16, "min": 1, "max": 64}),
            },
        }

    def fetch_task(
        self,
        task_id: str,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
        preview_frame_count: int = 16,
    ) -> dict[str, Any]:
        clean_id = task_id.strip()
        if not clean_id:
            raise ScenepondAPIError("请输入需要取回的 task_id。")

        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)

        task = client.wait_for_task(clean_id)
        artifacts = client.list_artifacts(clean_id)
        chosen = artifacts[0]
        artifact_type = str(chosen.get("type") or "")
        content_url = str(chosen["content_url"])
        mime = str(chosen.get("mime_type") or "")

        out_dir, _ = get_output_subfolder()
        safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", clean_id)[:64]

        if artifact_type == "image" or mime.startswith("image/"):
            ext = mimetypes.guess_extension(mime) or ".png"
            saved = client.download_artifact(content_url, out_dir / f"{safe_task}{ext}")
            img_tensor = load_image_files_as_tensor([saved])
            return {
                "ui": {},
                "result": (str(saved), img_tensor, img_tensor, content_url, clean_id),
            }

        return run_and_download_video_task(
            client,
            model_id=str(task.get("model") or "video"),
            parameters={},
            max_preview_frames=preview_frame_count,
            existing_task_id=clean_id,
        )


class ScenepondUploadImageNode:
    """Uploads a local ComfyUI IMAGE once to free Scenepond input storage and outputs scenepond-input://<uuid>."""

    CATEGORY = "Scenepond/Studio"
    FUNCTION = "upload"
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("reference_uri",)

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "image": ("IMAGE",),
            },
            "optional": {
                "config": ("SCENEPOND_CONFIG",),
                "api_key": ("STRING", {"default": ""}),
            },
        }

    def upload(
        self,
        image: Any,
        config: ScenepondConnectionConfig | None = None,
        api_key: str = "",
    ) -> tuple[str]:
        conn = resolve_connection_config(config=config, api_key=api_key)
        client = ScenepondClient(conn)
        refs = upload_tensor_images(client, image, prefix="studio_anchor")
        if not refs:
            raise ScenepondAPIError("未检测到有效输入图像。")
        return (refs[0],)


NODE_CLASS_MAPPINGS: dict[str, type] = {
    "ScenepondConfig": ScenepondConfigNode,
    "ScenepondTextToVideo": ScenepondTextToVideoNode,
    "ScenepondImageToVideo": ScenepondImageToVideoNode,
    "ScenepondReferenceToVideo": ScenepondReferenceToVideoNode,
    "ScenepondVideoEdit": ScenepondVideoEditNode,
    "ScenepondImageGenerateEdit": ScenepondImageGenerateEditNode,
    "ScenepondStoryboardDirector": ScenepondStoryboardDirectorNode,
    "ScenepondResumeTask": ScenepondResumeTaskNode,
    "ScenepondUploadImage": ScenepondUploadImageNode,
}

NODE_DISPLAY_NAME_MAPPINGS: dict[str, str] = {
    "ScenepondConfig": "Scenepond API Config 🔑",
    "ScenepondTextToVideo": "Scenepond Text to Video 🎬 (文生视频 · Seedance/HappyWan)",
    "ScenepondImageToVideo": "Scenepond First/Last Frame Video 🖼️➡️🎬 (首尾帧/商品视频)",
    "ScenepondReferenceToVideo": "Scenepond Multi-Reference Video 🎭🎬 (漫剧多角色一致性)",
    "ScenepondVideoEdit": "Scenepond Video Edit ✂️🎬 (视频风格/角色重绘)",
    "ScenepondImageGenerateEdit": "Scenepond Keyframe & SKU Retouch 🎨 (分镜图/电商换场景)",
    "ScenepondStoryboardDirector": "Scenepond Script & SKU Director 📝 (AI拆镜与卖点导演)",
    "ScenepondResumeTask": "Scenepond Fetch / Resume Task 🔄 (免费取回任务)",
    "ScenepondUploadImage": "Scenepond Upload Reference Image ☁️ (免费上传参考图)",
}
