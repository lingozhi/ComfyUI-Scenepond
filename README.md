# ComfyUI-Scenepond

**ComfyUI-Scenepond** is the official ComfyUI custom node suite for [Scenepond API (`https://open.scenepond.ai`)](https://open.scenepond.ai?utm_source=github&utm_medium=readme&utm_campaign=comfyui_scenepond) — built for AI short-drama, animation, and e-commerce studios. Run **AI script-to-shot direction → 1K/2K/4K character & product scene retouch → 5s–45s voiced multi-shot video** inside a single ComfyUI graph with **one API key**, zero local GPU VRAM requirements, and zero third-party S3/OSS setup.

- Pay-as-you-go per second / per image from a **`$1` starter or `$10` non-expiring Creator Pack** with **automatic `$0` settlement (`error.charged: false`) on failed tasks** and no monthly subscription reset
- Default UI is English, with native ComfyUI Chinese localization included under `locales/zh/` ([ComfyUI i18n spec](https://github.com/Comfy-Org/ComfyUI/pull/6558))
- **1-Click API Key & Browser Studio Trials (No RTX 5090 GPU Needed)**: [Get ComfyUI API Key (`$10` Creator Pack / `$1` Start)](https://open.scenepond.ai/en/keys?utm_source=comfyui_registry&utm_medium=readme&utm_campaign=comfyui_scenepond) · [Monthly Credit Expiry vs Pay-Per-Second Calculator](https://open.scenepond.ai/en/benchmarks/subscription-vs-pay-per-second?utm_source=comfyui_registry&utm_medium=readme&utm_campaign=comfyui_scenepond) · [Try Kling 4.5 3×3 28s–45s Cinema (`$0.0353/s`)](https://open.scenepond.ai/en/studio?mode=videos&model=scenepond-ks%2Fkling-v4.5-preview%2Fimage-to-video&remix=1&clip=kling-skyfall&utm_source=comfyui_registry&utm_medium=readme&utm_campaign=comfyui_scenepond) · [Try Seedance 2.6 Lip-Sync (`$0.0265/s`)](https://open.scenepond.ai/en/studio?mode=videos&model=scenepond-js%2Fseedance-2.6-flash%2Ftext-to-video&remix=1&clip=seedance-dialogue&utm_source=comfyui_registry&utm_medium=readme&utm_campaign=comfyui_scenepond)

---

## What a `$10` Non-Expiring Creator Pack Renders in ComfyUI (0 GB Local VRAM)

Skip `$32.56–$95/month` expiring web credit plans and `$1,999 MSRP / $3,500+ retail` RTX 5090 (32GB GDDR7) VRAM bottlenecks. One non-expiring Scenepond balance works across all 9 ComfyUI nodes (with 1-click PDF Commercial Receipts for team reimbursement):

| Engine in ComfyUI | Live Starting Rate | `$1` Quick Test | `$10` Non-Expiring Creator Pack | Failed-Task Billing |
| :--- | :--- | :--- | :--- | :--- |
| **Kling 4.5 Preview · KS** (`scenepond-ks/kling-v4.5-preview/*`) | **`$0.0353/s`** | ~28s | **~283s** (`10` × 28s 3×3 9-grid action movies or `56` × 5s clips) | **`$0` (`error.charged: false`)** |
| **Seedance 2.6 Flash · JS** (`scenepond-js/seedance-2.6-flash/*`) | **`$0.0162/s` (480p) / `$0.0265/s` (720p)** | ~37–61s | **~617s (480p) / ~377s (720p)** voiced lip-sync clips | **`$0` (`error.charged: false`)** |
| **HappyWan 45s Lipsync · JH** (`alibaba/happywan-jh/*`) | **`$0.0176/s`** | ~56s | **~568s** (`12` × 45s continuous spoken monologues) | **`$0` (`error.charged: false`)** |
| **Seedance 2.0 Fast / Mini · JS** (`scenepond-js/seedance-2.0-{fast\|mini}/*`) | **`$0.0103–$0.0132/s`** | ~75–97s | **~757–970s** (`151–194` × 5s motion & camera blocking drafts) | **`$0` (`error.charged: false`)** |
| **Muse Video 2 · NS** (`scenepond-ns/muse-video-2/*`) | **`$0.0096/s`** | ~104s | **~1,041s** (`208` × 5s storyboard layout previews) | **`$0` (`error.charged: false`)** |

---

## Featured Production Models (Built-in + Dynamic `/api/pricing` Discovery)

At startup, nodes query `GET https://open.scenepond.ai/api/pricing` (with offline fallback) to discover newly published `scenepond-task` models and adapt parameters to their live JSON Schemas:

| Model Family | Tasks | Model IDs | Highlights |
| :--- | :--- | :--- | :--- |
| **Seedance 2.6 Flash · JS** | Text / Image / Reference to Video | `scenepond-js/seedance-2.6-flash/{text-to-video \| image-to-video \| reference-to-video}` | High-throughput voiced workhorse (`$0.0265/s`, ~37s per `$1`) with native lip-sync & multi-reference consistency |
| **Seedance 2.6 · JS** | Text / Image / Reference to Video | `scenepond-js/seedance-2.6/{text-to-video \| image-to-video \| reference-to-video}` | Flagship cinema quality (`$0.0824/s`) with spoken lip-sync dialogue, combat foley & multi-character locking |
| **Kling 4.5 Preview · KS** | Text / Image to Video | `scenepond-ks/kling-v4.5-preview/{text-to-video \| image-to-video}` | Value KS route (`$0.0353/s`), **3–45s single-pass cinema** & **3×3 9-grid storyboard to multi-shot action** (~`$0.99` per 28s 9-shot run) |
| **HappyWan · JH** | Text / Image / Reference to Video | `alibaba/happywan-jh/{text-to-video \| image-to-video \| reference-to-video}` | Ultra-low-price JH route (`$0.0176/s`), up to **45-second continuous spoken lip-sync monologues** (~`$0.79` per 45s take) |
| **Seedance 2.0 Mini · JS** | Text / Image / Reference to Video | `scenepond-js/seedance-2.0-mini/{text-to-video \| image-to-video \| reference-to-video}` | **New!** Silent motion drafts at **`$0.0132/s`** (~75s per `$1`, 53% below standard tier) |
| **Muse Video 2 · NS** | Text / Image / Reference to Video | `scenepond-ns/muse-video-2/{text-to-video \| image-to-video \| reference-to-video}` | Ultra-low-cost storyboard drafts from **`$0.0096/s`** (~104s per `$1`) |
| **Seedance 2.6 / Kling 4.5 (Standard)** | Text / Image / Reference / Video Edit | `bytedance/seedance-2.6/*`, `kwaivgi/kling-v4.5-preview/*` | Priority queues, up to 4K resolution, `Idempotency-Key` receipt recovery, `video-edit`, and `video-extend` |
| **Nano Banana 3 / Seedream 5.5 / GPT Image 2.6** | Text to Image / Image Edit | `google/nano-banana-3/*`, `bytedance/seedream/v5.5/*`, `openai/gpt-image-2.6/*` | 1K/2K/4K character turnaround sheets & 100% geometry-preserving SKU scene retouch |

---

## Key Capabilities & Security Design

1. **Zero-OSS Local `IMAGE` Upload**: Wire any ComfyUI `LoadImage` or upstream `IMAGE` tensor directly into video/image nodes. Inputs upload automatically to `POST /v1/media/images` (`scenepond-input://<uuid>`) with per-account SHA-256 session caching.
2. **In-Node Voiced MP4 Player**: `web/js/scenepond_preview.js` embeds a looping HTML5 video player with audio and one-click `Download MP4` right inside video nodes.
3. **Seamless Shot Chaining (`last_frame` → `first_frame`)**: Video nodes output a decoded `last_frame` (`IMAGE`) tensor ready to wire straight into the next shot's `first_frame`.
4. **Workflow-Safe Host Isolation**:
   - Workflows cannot override the API host; API requests are strictly locked to official HTTPS hosts (`open.scenepond.ai`, `api.scenepond.ai`) configured locally via environment or `scenepond_config.json`.
   - Artifact downloads disable automatic HTTP redirects and validate every redirect hop strictly against official HTTPS media hosts (`open.scenepond.ai`, `api.scenepond.ai`, `media.scenepond.ai`) without cross-origin token leakage.
5. **Zero Double-Charge Protection**:
   - Timed-out `POST /v1/tasks` calls are **never** auto-retried; Seedance routes recover committed tasks via `GET /v1/tasks/receipts/{key}`.
   - Interrupted local runs can be resumed for free anytime within 14 days via **Scenepond Fetch / Resume Task**.

---

## Installation

### Option 1: ComfyUI-Manager & Official Comfy Registry (Recommended)
Search for **`ComfyUI-Scenepond`** (or **`Kling 4.5`**, **`Seedance`**, **`HappyWan`**, **`lipsync`**) in **ComfyUI-Manager** and click **Install**, or install via `comfy-cli`:
```bash
comfy node install comfyui-scenepond
```
Then restart ComfyUI.

### Option 2: Manual Git Clone
```bash
cd ComfyUI/custom_nodes
git clone https://github.com/lingozhi/ComfyUI-Scenepond.git
pip install -r ComfyUI-Scenepond/requirements.txt
```
Restart ComfyUI and right-click the canvas → **Add Node → `Scenepond`**.

---

## API Key Configuration (Choose One)

Create an API key at [https://open.scenepond.ai/en/keys](https://open.scenepond.ai/en/keys?utm_source=comfyui_registry&utm_medium=readme_setup&utm_campaign=comfyui_scenepond) (`$1` quick test or `$10` non-expiring Creator Pack):

1. **Environment variable (recommended for shared workstations)**: `export SCENEPOND_API_KEY="sk-..."`
2. **Local config file**: Copy `scenepond_config.example.json` to `scenepond_config.json` (git-ignored) and set `"api_key"`.
3. **Canvas node**: Add **Scenepond API Config**, enter `sk-...`, and connect `config` to downstream nodes.

---

## Included Nodes (9 Total)

| Node Display Name | Category | Purpose |
| :--- | :--- | :--- |
| **Scenepond API Config** | `Scenepond/Studio` | Shared API key, per-task max reservation quota guard, and polling timeouts |
| **Scenepond Script & SKU Director** | `Scenepond/Studio` | Converts a story beat or product brief into paired `image_prompt` + `video_prompt` outputs |
| **Scenepond Keyframe & SKU Retouch** | `Scenepond/Image` | Character keyframe generation & 1K/2K/4K geometry-preserving product scene swap |
| **Scenepond Text to Video** | `Scenepond/Video` | Voiced text-to-video across Seedance 2.6, Kling 4.5 KS, HappyWan 45s, Muse Video 2, Wan 3.0, and LTX-2.5 |
| **Scenepond First/Last Frame Video** | `Scenepond/Video` | Start/end-frame controlled video, 9-grid multi-shot action, & e-commerce hero videos |
| **Scenepond Multi-Reference Video** | `Scenepond/Video` | Locks character A + character B + scene/prop identity across multi-character dialogue shots |
| **Scenepond Video Edit** | `Scenepond/Video` | Restyles lighting, aesthetics, or subjects on an existing video clip |
| **Scenepond Fetch / Resume Task** | `Scenepond/Studio` | Retrieves or resumes polling any existing `task_id` within 14 days at zero cost |
| **Scenepond Upload Reference Image** | `Scenepond/Studio` | Uploads an `IMAGE` tensor once and outputs `scenepond-input://<uuid>` for multi-shot reuse |

---

## Example Workflows (6 Drag-and-Drop JSON Templates)

Drag any JSON file from [`examples/`](./examples/) directly onto the ComfyUI canvas (if `ComfyUI-Scenepond` is not yet installed, **ComfyUI-Manager → Install Missing Custom Nodes** will detect and install it in one click):

1. [`examples/01_comic_drama_character_to_multishot.json`](./examples/01_comic_drama_character_to_multishot.json) — **Story Brief → AI Shot Director → 9:16 Keyframe → Two-Shot Chained Voiced Video**
2. [`examples/02_ecommerce_sku_photo_to_hero_video.json`](./examples/02_ecommerce_sku_photo_to_hero_video.json) — **Local Product Photo → Scene-Preserving 1K/4K Hero Image → 5s Product Motion Video**
3. [`examples/03_multimodal_reference_to_video.json`](./examples/03_multimodal_reference_to_video.json) — **Character A + Character B + Scene Reference → Consistent Two-Character Voiced Scene**
4. [`examples/04_8gb_low_vram_no_oom_voiced_video.json`](./examples/04_8gb_low_vram_no_oom_voiced_video.json) — **8GB/12GB Laptop No-OOM Fix: Local `LoadImage` → Cloud Voiced Image-to-Video (0 GB Local VRAM)**
5. [`examples/05_happywan_45s_continuous_lip_sync_dialogue.json`](./examples/05_happywan_45s_continuous_lip_sync_dialogue.json) — **HappyWan 45-Second Continuous Spoken Lip-Sync Monologue (`$0.0176/s`)**
6. [`examples/06_kling_4_5_9_grid_storyboard_28s_action.json`](./examples/06_kling_4_5_9_grid_storyboard_28s_action.json) — **3×3 9-Grid Storyboard Sheet → Kling 4.5 28-Second Continuous Multi-Shot Action Video**

## License

MIT License
