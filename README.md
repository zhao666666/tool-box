# Image-Conversion · 图片转文档

本地优先的 Web 工具：上传图片 → OCR 识别 → 生成可编辑的 **Word / Excel / 可搜索 PDF / TXT / Markdown**。

- 识别全部在本地完成（RapidOCR，onnxruntime 推理），图片不会上传到任何外部服务
- 自动路由：检测到有框线表格走表格管线（保留合并单元格），否则按文本段落重建
- 表格区域自动定位（表格只占图片一角也能识别），表格框之外的文字（抬头、落款日期）也会保留
- **logo/印章保留**：自动提取图片中的图形区域（彩色徽标、红章等），裁剪后嵌入 Word 和 Excel 输出
- 符号网格表优化：★ 等符号单元格做全表归一化（文本 + 墨迹形状模板双重校验），逐月检查表可干净还原
- 单元格识别优先 rec-only（置信度高时明显优于完整管线），多张图片按顺序合并为一个文档（Excel 中每张图一个工作表）

## 快速开始

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8300
```

打开 http://127.0.0.1:8300 即可使用。

> RapidOCR 首次运行会自动下载模型（约十几 MB），需要联网；之后完全离线可用。

## 输出格式说明

| 格式 | 说明 |
|---|---|
| `docx` | 可编辑 Word：段落重建 + 标题样式（按行高识别）+ 相对字号 + 真实表格 |
| `pdf` | 可搜索 PDF：原图作页面背景，OCR 文字以隐形图层叠加，外观不变但可选中、复制、搜索 |
| `xlsx` | Excel：表格页转为工作表网格（含合并单元格、表头加粗），文本页转为 A 列段落 |
| `txt` / `md` | 纯文本 / Markdown（标题 `#`、表格转 GFM 语法） |

## 项目结构

```
backend/
├── app/
│   ├── main.py               # FastAPI 入口 + 静态页托管
│   ├── api/routes.py         # POST /api/convert、GET /api/download/{job_id}
│   ├── core/
│   │   ├── ocr/              # OCR 引擎抽象接口 + RapidOCR 实现 + LLM 占位（v2）
│   │   ├── preprocess.py     # EXIF 方向、旋转纠偏
│   │   ├── layout.py         # 版面重建：行→段落聚类、标题检测
│   │   ├── table.py          # 表格线检测 → 网格重建 → 合并单元格 → 逐格 OCR
│   │   ├── pipeline.py       # 转换管线编排
│   │   └── renderers/        # docx / pdf / xlsx / txt 渲染器
│   └── static/index.html     # 前端单页（Vue 3 CDN，无构建链）
└── tests/                    # 单元测试 + 真实 OCR 集成测试
```

## 测试

```bash
cd backend
.venv/bin/python -m pytest                    # 全部（含真实 OCR 集成测试）
SKIP_OCR=1 .venv/bin/python -m pytest -m "not integration"   # 仅结构/渲染器单测
```

## 已知边界

- **表格识别面向有框线表格**（票据、表格截图的主流形态）；无框线表格会按普通文本处理。v2 计划接入视觉大模型引擎兜底（接口已在 `core/ocr/base.py` 预留，`OCR_ENGINE=llm` 切换）。
- **版面重建假定单栏**；多栏杂志类排版不在 v1 范围。
- 行首缩进 / 行距启发式分段对常规文档有效，极端排版可能分段偏差。

## v2 方向（预留）

- `llm_engine.py`：视觉大模型 OCR（GLM-4V / Qwen-VL 等 OpenAI 兼容接口），用于复杂版面与无框线表格
- 异步任务队列（当前为同步转换，单图秒级，个人使用足够）
- 识别结果在线编辑后再导出
