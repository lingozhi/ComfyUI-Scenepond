from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

try:
    import torch
except ImportError:  # pragma: no cover - allows standalone unit testing without PyTorch
    torch = None  # type: ignore[assignment]


def to_image_tensor(array_bhwc_float32: np.ndarray) -> Any:
    """Converts a [B, H, W, 3] float32 [0, 1] numpy array into a ComfyUI IMAGE tensor."""
    clipped = np.clip(array_bhwc_float32.astype(np.float32, copy=False), 0.0, 1.0)
    if torch is not None:
        return torch.from_numpy(clipped)
    return clipped


def to_numpy_bhwc(images: Any) -> np.ndarray:
    """Converts a ComfyUI IMAGE tensor ([B, H, W, C] or [H, W, C]) to numpy float32 [B, H, W, 3]."""
    if torch is not None and isinstance(images, torch.Tensor):
        arr = images.detach().cpu().numpy()
    else:
        arr = np.asarray(images)

    if arr.ndim == 3:
        arr = arr[np.newaxis, ...]
    if arr.ndim != 4 or arr.shape[-1] not in (3, 4):
        raise ValueError(f"Expected ComfyUI IMAGE shape [B, H, W, 3/4], got {arr.shape}")
    if arr.shape[-1] == 4:
        arr = arr[..., :3]
    return np.clip(arr.astype(np.float32, copy=False), 0.0, 1.0)


def image_tensor_to_png_bytes_list(images: Any) -> list[bytes]:
    """Encodes each frame in a ComfyUI IMAGE batch into lossless PNG bytes."""
    batch = to_numpy_bhwc(images)
    encoded: list[bytes] = []
    for index in range(batch.shape[0]):
        rgb_uint8 = np.round(batch[index] * 255.0).astype(np.uint8)
        pil_img = Image.fromarray(rgb_uint8, mode="RGB")
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG", optimize=False)
        encoded.append(buf.getvalue())
    return encoded


def load_image_files_as_tensor(paths: list[Path]) -> Any:
    """Loads one or more downloaded image files into a single ComfyUI IMAGE batch.

    If multiple images have different dimensions, resizes subsequent images to the
    first image's dimensions so ComfyUI batch stacking never raises shape mismatch.
    """
    frames: list[np.ndarray] = []
    target_size: tuple[int, int] | None = None
    for path in paths:
        with Image.open(path) as img:
            rgb = img.convert("RGB")
            if target_size is None:
                target_size = rgb.size
            elif rgb.size != target_size:
                rgb = rgb.resize(target_size, Image.Resampling.LANCZOS)
            arr = np.asarray(rgb, dtype=np.float32) / 255.0
            frames.append(arr)

    if not frames:
        return placeholder_frame_tensor("No image output")
    return to_image_tensor(np.stack(frames, axis=0))


def extract_video_preview_and_last_frame(
    video_path: Path,
    *,
    max_preview_frames: int = 16,
) -> tuple[Any, Any]:
    """Extracts (preview_frames_tensor [N, H, W, 3], last_frame_tensor [1, H, W, 3]) from an MP4 file.

    `last_frame` is always the exact final decoded frame of the clip so comic-drama
    (漫剧) studios can wire Shot N's `last_frame` directly into Shot N+1's `first_frame`.
    """
    sample_cap = max(1, int(max_preview_frames))
    rgb_frames = (
        _decode_frames_pyav(video_path, sample_cap)
        or _decode_frames_cv2(video_path, sample_cap)
        or _decode_frames_ffmpeg(video_path, sample_cap)
    )

    if not rgb_frames:
        fallback = placeholder_frame_tensor(f"Saved MP4:\n{video_path.name}")
        return fallback, fallback

    preview_stack = np.stack(rgb_frames, axis=0).astype(np.float32) / 255.0
    last_stack = preview_stack[-1:, ...]
    return to_image_tensor(preview_stack), to_image_tensor(last_stack)


def _decode_frames_pyav(video_path: Path, max_frames: int) -> list[np.ndarray]:
    try:
        import av  # type: ignore[import-not-found]
    except ImportError:
        return []

    try:
        all_frames: list[np.ndarray] = []
        with av.open(str(video_path)) as container:
            stream = next((s for s in container.streams if s.type == "video"), None)
            if stream is None:
                return []
            total = int(stream.frames or 0)
            stride = max(1, total // max_frames) if total > max_frames else 1
            last_arr: np.ndarray | None = None
            for idx, frame in enumerate(container.decode(stream)):
                arr = frame.to_ndarray(format="rgb24")
                last_arr = arr
                if idx % stride == 0 and len(all_frames) < max_frames:
                    all_frames.append(arr)
            if last_arr is not None:
                if not all_frames:
                    all_frames.append(last_arr)
                elif not np.array_equal(all_frames[-1], last_arr):
                    if len(all_frames) >= max_frames and len(all_frames) > 1:
                        all_frames[-1] = last_arr
                    else:
                        all_frames.append(last_arr)
        return all_frames
    except Exception:
        return []


def _decode_frames_cv2(video_path: Path, max_frames: int) -> list[np.ndarray]:
    try:
        import cv2  # type: ignore[import-not-found]
    except ImportError:
        return []

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return []
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        stride = max(1, total // max_frames) if total > max_frames else 1
        frames: list[np.ndarray] = []
        last_rgb: np.ndarray | None = None
        idx = 0
        while True:
            ok, bgr = cap.read()
            if not ok or bgr is None:
                break
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            last_rgb = rgb
            if idx % stride == 0 and len(frames) < max_frames:
                frames.append(rgb)
            idx += 1
        if last_rgb is not None:
            if not frames:
                frames.append(last_rgb)
            elif not np.array_equal(frames[-1], last_rgb):
                if len(frames) >= max_frames and len(frames) > 1:
                    frames[-1] = last_rgb
                else:
                    frames.append(last_rgb)
        return frames
    except Exception:
        return []
    finally:
        cap.release()


def _decode_frames_ffmpeg(video_path: Path, max_frames: int) -> list[np.ndarray]:
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        return []

    try:
        probe = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,nb_frames,duration",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        info = json.loads(probe.stdout)
        streams = info.get("streams") or []
        if not streams:
            return []
        width = int(streams[0]["width"])
        height = int(streams[0]["height"])
        frame_bytes = width * height * 3

        # Decode preview sample + exact last frame using ffmpeg rawvideo rgb24
        duration = float(streams[0].get("duration") or 5.0)
        fps = max(0.5, min(8.0, max_frames / max(duration, 0.5)))
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-v",
                "error",
                "-i",
                str(video_path),
                "-vf",
                f"fps={fps:.3f}",
                "-frames:v",
                str(max_frames),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ],
            capture_output=True,
            timeout=60,
            check=True,
        )
        raw = proc.stdout
        count = len(raw) // frame_bytes
        frames = [
            np.frombuffer(
                raw[i * frame_bytes : (i + 1) * frame_bytes], dtype=np.uint8
            )
            .reshape((height, width, 3))
            .copy()
            for i in range(count)
        ]

        # Extract exact final frame via -sseof -0.1
        tail_proc = subprocess.run(
            [
                ffmpeg_bin,
                "-v",
                "error",
                "-sseof",
                "-0.15",
                "-i",
                str(video_path),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if len(tail_proc.stdout) >= frame_bytes:
            tail_raw = tail_proc.stdout[-frame_bytes:]
            last_frame = (
                np.frombuffer(tail_raw, dtype=np.uint8)
                .reshape((height, width, 3))
                .copy()
            )
            if not frames:
                frames.append(last_frame)
            elif len(frames) >= max_frames and len(frames) > 1:
                frames[-1] = last_frame
            else:
                frames.append(last_frame)
        return frames
    except Exception:
        return []


def placeholder_frame_tensor(label: str, width: int = 640, height: int = 360) -> Any:
    img = Image.new("RGB", (width, height), color=(18, 22, 33))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(16, 16), (width - 16, height - 16)], outline=(78, 128, 238), width=2)
    draw.text((36, 42), "Scenepond Media Saved", fill=(235, 240, 255))
    draw.text((36, 82), label[:240], fill=(170, 185, 215))
    arr = (np.asarray(img, dtype=np.float32) / 255.0)[np.newaxis, ...]
    return to_image_tensor(arr)
