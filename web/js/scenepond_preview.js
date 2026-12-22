import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const VIDEO_NODES = new Set([
  "ScenepondTextToVideo",
  "ScenepondImageToVideo",
  "ScenepondReferenceToVideo",
  "ScenepondVideoEdit",
  "ScenepondResumeTask",
]);

app.registerExtension({
  name: "Scenepond.VideoPreview",
  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (!VIDEO_NODES.has(nodeData.name)) {
      return;
    }

    const origOnExecuted = nodeType.prototype.onExecuted;
    nodeType.prototype.onExecuted = function (message) {
      if (origOnExecuted) {
        origOnExecuted.apply(this, arguments);
      }

      const videos = message?.scenepond_videos;
      if (!Array.isArray(videos) || videos.length === 0) {
        return;
      }

      const item = videos[0];
      const params = new URLSearchParams({
        filename: item.filename || "",
        subfolder: item.subfolder || "scenepond",
        type: item.type || "output",
      });
      const videoSrc = api.apiURL(`/view?${params.toString()}`);

      if (!this._scenepondPreviewEl) {
        const container = document.createElement("div");
        container.style.cssText =
          "display:flex;flex-direction:column;gap:6px;padding:6px;background:#111520;border:1px solid #2b3550;border-radius:8px;box-sizing:border-box;width:100%;";

        const videoEl = document.createElement("video");
        videoEl.controls = true;
        videoEl.loop = true;
        videoEl.playsInline = true;
        videoEl.preload = "metadata";
        videoEl.style.cssText =
          "width:100%;max-height:280px;border-radius:6px;background:#000;object-fit:contain;";

        const footer = document.createElement("div");
        footer.style.cssText =
          "display:flex;justify-content:space-between;align-items:center;font-size:11px;color:#9fb0d6;padding:0 2px;";

        const taskSpan = document.createElement("span");
        taskSpan.style.cssText =
          "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:68%;font-family:monospace;";

        const downloadLink = document.createElement("a");
        downloadLink.textContent = "Download MP4";
        downloadLink.style.cssText =
          "color:#6ea8fe;text-decoration:none;font-weight:600;flex-shrink:0;";

        footer.appendChild(taskSpan);
        footer.appendChild(downloadLink);
        container.appendChild(videoEl);
        container.appendChild(footer);

        this._scenepondPreviewEl = { container, videoEl, taskSpan, downloadLink };

        if (typeof this.addDOMWidget === "function") {
          this.addDOMWidget("scenepond_video_preview", "preview", container, {
            serialize: false,
            hideOnZoom: false,
          });
        }
      }

      const { videoEl, taskSpan, downloadLink } = this._scenepondPreviewEl;
      videoEl.src = videoSrc;
      taskSpan.textContent = item.task_id ? `Task: ${item.task_id}` : item.filename;
      taskSpan.title = item.task_id || item.filename || "";
      downloadLink.href = videoSrc;
      downloadLink.download = item.filename || "scenepond.mp4";

      videoEl.onloadedmetadata = () => {
        if (typeof this.setSize === "function" && Array.isArray(this.size)) {
          this.setSize([Math.max(this.size[0], 340), Math.max(this.size[1], 520)]);
        }
        app.graph?.setDirtyCanvas(true, true);
      };
    };
  },
});
