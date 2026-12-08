# 使用流程图像资产说明

## 输出

- `usage_workflow_strip.png`：2700 × 1320 px，RGB PNG。由两张现有前端截图裁剪/排版，并附加中文步骤、状态与真实性边界标注；未改动截图源或产品文件。

## 来源与实际交互

1. **进入对话**：取自 `../screenshots/mylocalai-chat-home.png`（1492 × 1780 px）。`../screenshots/SCREENSHOT_NOTES.md` 记录该图为本地项目首页欢迎空态；只打开首页，未输入或提交内容，也没有执行分析/检索。
2. **填入待分析文本**：取自 `../screenshots_v2/usage-input-controls.png`（780 × 153 px），这是 `../screenshots_v2/usage-prefilled.png` 中真实 `.chat-composer` 的像素裁切。`../screenshots_v2/USAGE_CAPTURE_NOTES.md`、`capture_local_demo.py` 和 `capture_usage_screenshots.py` 记录：浏览器加载项目原有前端静态资源，在 `127.0.0.1:8017` 隔离演示环境中点选页面内置例句后，由原生输入框呈现预填状态；发送按钮可见但未点击，采集时消息节点数为 0。隔离服务提供空数据 stub，没有 `/api/chat` 分析处理器，外部请求被阻止。

## 真实性边界

两张截图均为 MyLocalAI 实际前端页面/控件像素，不是重新绘制的 UI。第②步的页面数据来自本机空数据 stub，预填内容只是页面内置示例；没有提交文本，没有调用模型、检索或抓取，没有真实分析结果、证据或判定输出。图中箭头仅表示从打开对话到填入文本的步骤顺序，不表示已发送或已完成分析。
