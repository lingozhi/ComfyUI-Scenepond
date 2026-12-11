# ComfyUI-Scenepond 🎬 — 漫剧与电商工作室零代码 AI 视频节点包

**ComfyUI-Scenepond** 是面向**AI 漫剧/短剧工作室**与**电商视觉工作室**打造的开源 ComfyUI 官方节点包。无需本地 24GB/48GB 显卡算力、无需配置第三方 OSS 图床、无需写一行代码，仅需 **一个 Scenepond API Key** 即可在一个画布内跑通**「AI 剧本拆镜 / 卖点提炼 → 角色设定与白底图换场景 → 5s~45s 多镜头连续有声视频」**全链路。

- 无包月会员、按秒计费、余额永不过期
- 在线 Studio 实测对比：[https://open.scenepond.ai/zh/studio?mode=videos&model=scenepond-js%2Fseedance-2.5%2Ftext-to-video](https://open.scenepond.ai/zh/studio?mode=videos&model=scenepond-js%2Fseedance-2.5%2Ftext-to-video)

---

## 💰 线上主力推荐模型清单（节点下拉菜单已内置 + `/api/pricing` 动态同步）

节点启动时会自动尝试从公开接口 `GET https://open.scenepond.ai/api/pricing` 拉取最新 `scenepond-task` 模型与实时 JSON Schema（离线环境下自动回退内置清单）：

| 系列定位 | 任务类型 | 线上精确 `model` ID | 线路特点与推荐场景 |
| :--- | :--- | :--- | :--- |
| **Seedance 2.5（高性价比主力）** | 文 / 图 / 参考生视频 | `scenepond-js/seedance-2.5/{text-to-video \| image-to-video \| reference-to-video}` | **JS 稳定低价主力**（720P + 原生音画低至 `$0.0471/s`），漫剧与电商日常主力 |
| **HappyWan（超低价 45s 长镜头）** | 文 / 图 / 参考生视频 | `alibaba/happywan-jh/{text-to-video \| image-to-video \| reference-to-video}` | **JH 特惠线路**（480P 低至 `$0.0188/s`，720P `$0.0414/s`），**最长 45 秒一镜到底 + 原生口型同步** |
| **Seedance 2.5 Flash（极速草稿）** | 文 / 图 / 参考生视频 | `scenepond-js/seedance-2.5-flash/{text-to-video \| image-to-video \| reference-to-video}` | 分镜草稿与高频批量快速测试 |
| **Seedance 2.5（旗舰标准队列）** | 文 / 图 / 参考 / 视频编辑 | `bytedance/seedance-2.5/{text-to-video \| image-to-video \| reference-to-video \| video-edit}` | 最高优先级标准线路，支持 `Idempotency-Key` 断网回执恢复与视频风格重绘 |
| **HappyWan / Prime（标准线路）** | 文 / 图 / 参考生视频 | `alibaba/happywan/{...}` / `alibaba/happywan-prime/{...}` | 标准高可用线路，适合漫剧长对白与口播主镜头 |

---

## ✨ 为什么漫剧与电商工作室直接用它？

1. **本地图片免图床直连**：直接把 ComfyUI 的 `LoadImage` 或上游生成的 `IMAGE` 连进视频节点，插件自动通过 Scenepond 免费输入存储（`POST /v1/media/images`）上传为 `scenepond-input://<uuid>` 并按账户隔离 + SHA-256 缓存复用，省去自建阿里云 OSS / S3 图床。
2. **节点内直接播放有声 MP4**：内置前端视频预览扩展（`web/js/scenepond_preview.js`），生成完毕后**直接在节点内循环播放有声视频**并提供一键下载按钮，无需额外安装 `VideoHelperSuite`。
3. **漫剧连续长镜头「尾帧直连下一镜首帧」**：每个视频节点原生输出精确解码的 `last_frame` (`IMAGE`)，直接拖线连入下一镜的 `first_frame` 即可实现多镜头丝滑接力。
4. **智能 Schema 参数适配**：切换 JS / JH / CS / Standard 通道或切换 Seedance / HappyWan / Wan 3.0 模型时，节点根据实时 `/api/pricing` Schema 与家族规则自动适配 `image_url` / `image_urls` / `start_image_url` 及音频开关，绝不报 `400 invalid_parameters`。
5. **防重复扣费铁律**：
   - `POST /v1/tasks` 网络超时**绝不自动重发扣费请求**；`bytedance/seedance-2.5/*` 自动携带 `Idempotency-Key` 并走 `/v1/tasks/receipts/{key}` 回执恢复。
   - 轮询自动识别 `submitting` / `queued` / `processing` 以及 `attention.code === "generation_delayed"` / `"provider_query_retrying"` 繁忙提示，耐心等待不误判。
   - 若关闭了浏览器或取消本地等待，随时将控制台打印的 `task_id` 粘贴进 **Scenepond Fetch / Resume Task 🔄** 节点**免费取回 14 天内的成品**。

---

## 🚀 3 分钟零代码安装

### 方式一：通过 ComfyUI-Manager 安装（推荐）
打开 ComfyUI 右侧 **Manager** → **Install via Git URL** → 输入仓库地址并重启 ComfyUI。

### 方式二：手动放入 `custom_nodes`
```bash
cd ComfyUI/custom_nodes
git clone https://github.com/lingozhi/ComfyUI-Scenepond.git
pip install -r ComfyUI-Scenepond/requirements.txt
```
重启 ComfyUI 后，在画布右键菜单 **Add Node → `Scenepond`** 即可看到全部 9 个节点。

---

## 🔑 配置 API Key（三选一）

前往 [https://open.scenepond.ai](https://open.scenepond.ai) 创建 API Key 后任选一种：

1. **画布统一配置**：拖出 `Scenepond API Config 🔑` 节点，粘贴 `sk-...`，将 `config` 连给画布上的节点。
2. **本地配置文件（工作室多机推荐）**：复制 `scenepond_config.example.json` 为 `scenepond_config.json` 并填入 `api_key`（已被 `.gitignore` 保护）。
3. **环境变量**：启动前设置 `export SCENEPOND_API_KEY="sk-..."`。

---

## 🧩 节点一览（共 9 个）

| 节点显示名称 | 分类 | 核心用途 |
| :--- | :--- | :--- |
| **Scenepond API Config 🔑** | `Scenepond/Studio` | 统一管理 API Key、网关地址、单次最大预扣额度熔断与轮询间隔 |
| **Scenepond Script & SKU Director 📝** | `Scenepond/Studio` | 同一个 Key 调 `/v1/chat/completions`：内置**漫剧分镜导演**与**电商卖点视觉导演**双预设，一键生成首帧图 Prompt + 动态运镜 Prompt |
| **Scenepond Keyframe & SKU Retouch 🎨** | `Scenepond/Image` | 漫剧角色设定关键帧，或电商白底图 100% 保真换生活场景（Seedream 5.5、Nano Banana 3 1K/2K/4K、GPT Image 2.6） |
| **Scenepond Text to Video 🎬** | `Scenepond/Video` | 文生有声视频（默认内置 `scenepond-js/seedance-2.5` 与 `alibaba/happywan-jh` 45s 超低价长镜头） |
| **Scenepond First/Last Frame Video 🖼️➡️🎬** | `Scenepond/Video` | 首帧/首尾帧控场生视频：漫剧首尾帧精准过渡、电商精修商品图转 5 秒动态主图视频 |
| **Scenepond Multi-Reference Video 🎭🎬** | `Scenepond/Video` | 同时拖入**角色 A + 角色 B + 场景/道具图**（可附加参考动作视频与配音音频 URL），跨镜头锁死人物五官与服装 |
| **Scenepond Video Edit ✂️🎬** | `Scenepond/Video` | 基于 `seedance-2.5/video-edit` 对已有实拍/生成视频进行风格转换、光影重绘或角色替换 |
| **Scenepond Fetch / Resume Task 🔄** | `Scenepond/Studio` | 粘贴已有 `task_id` 免费查询进度并下载 14 天有效期内的视频或图片 |
| **Scenepond Upload Reference Image ☁️** | `Scenepond/Studio` | 将角色母图或商品白底图上传一次输出 `scenepond-input://<uuid>` 供多镜头复用 |

---

## 📂 开箱即用工作室模板（直接拖进 ComfyUI 窗口！）

1. [`examples/01_comic_drama_character_to_multishot.json`](./examples/01_comic_drama_character_to_multishot.json) — **【漫剧工作室】中文剧本 → AI 拆镜 → 9:16 角色首帧 → 双镜头尾帧无缝接力有声短剧**
2. [`examples/02_ecommerce_sku_photo_to_hero_video.json`](./examples/02_ecommerce_sku_photo_to_hero_video.json) — **【电商工作室】本地商品白底图 → 保真换场景主图 (1K/4K) → 5 秒高转化主图视频**
3. [`examples/03_multimodal_reference_to_video.json`](./examples/03_multimodal_reference_to_video.json) — **【漫剧双人对手戏】角色 A + 角色 B + 场景设定图 → 多模态一致性有声视频**

## 📄 License

MIT License
