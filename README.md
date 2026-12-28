# ToolBox · 本地工具箱

自部署的本地 Web 工具箱：**搜索导航首页**（壁纸 + 多引擎搜索栏 + 书签文件夹 + 天气）+ **文档工具**（图片转文档 + Markdown 转 HTML / PDF + HTML 转 PDF / 图片）+ **JSON 工具**（大体积格式化 / 压缩 / 可折叠渲染）+ **开发工具**（时间戳、编码、Diff、正则、UUID、随机字符串生成、JWT）+ **专注计时器**（番茄工作法 + 待办 + 背景音乐）+ **网页阅读器**（小说抓取 / 正文提纯 / TXT 导入，隐藏入口）。全部处理本地完成，数据不出服务器。

页面路由：`/` 首页 · `/document` 文档工具（图片转文档 / Markdown / HTML 转换）· `/json` JSON 工具 · `/devtools` 开发工具 · `/timer` 专注计时器 · `/reader` 网页阅读器（入口在文档工具页第 4 个标签，不进全局导航）。旧地址 `/convert` 和 `/markdown` 自动跳转。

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
.venv/bin/python -m playwright install chromium
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8300
```

打开 http://127.0.0.1:8300 即可使用。

> 本机 `localhost` / `127.0.0.1` 属于安全上下文（Secure Context），全部浏览器能力可用；若改为通过 `http://服务器IP:8300` 访问，AES-GCM、`crypto.randomUUID`、剪贴板、Document PiP、PWA 安装等需要 HTTPS 的功能将不可用，详见「外网访问建议」。

> RapidOCR 首次运行会自动下载模型（约十几 MB），需要联网；之后完全离线可用。  
> Playwright 首次安装 Chromium 也需联网；Docker 镜像会在构建期自动完成。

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
│   ├── main.py               # FastAPI 入口 + 静态页托管（/、/document、/json、/devtools、/timer）
│   ├── api/routes.py         # 转换、下载、天气、搜索联想、音乐元数据、Markdown 接口
│   ├── core/
│   │   ├── ocr/              # OCR 引擎抽象接口 + RapidOCR 实现 + LLM 占位（v2）
│   │   ├── preprocess.py     # EXIF 方向、旋转纠偏
│   │   ├── layout.py         # 版面重建：行→段落聚类、标题检测
│   │   ├── table.py          # 表格线检测 → 网格重建 → 合并单元格 → 逐格 OCR
│   │   ├── pipeline.py       # 转换管线编排
│   │   ├── cleanup.py        # 任务目录 TTL 清理
│   │   ├── reader.py         # 网页阅读器抓取：SSRF 防护 + 编码自适应 + 正文提纯
│   │   └── renderers/        # docx / pdf / xlsx / txt / Markdown / HTML 渲染器
│   └── static/               # 前端单页（无构建链）
│       ├── common.css        # 各页共享设计系统（容器/导航/卡片/按钮）
│       ├── shared.js         # 全站共享组件与工具函数（导航、Toast、转义等）
│       ├── home.html         # 搜索导航首页（壁纸 + 书签，原生 JS）
│       ├── wallpaper.js      # 首页壁纸管理（IndexedDB / 渐变）
│       ├── json.html + json-worker.js  # JSON 工具（Vue 3 + Web Worker）
│       ├── devtools.html     # 开发工具（原生 JS）
│       ├── document.html     # 图片转文档 + Markdown / HTML 转换与可视化预览编辑
│       ├── timer.html        # 专注计时器（原生 JS）
│       ├── reader.html       # 网页阅读器（原生 JS，入口在文档工具页）
│       ├── reader-manifest.json + icons/  # 阅读器 PWA 安装配置与图标
│       └── vendor/           # 本地化前端第三方库（Vue 3 等）
└── tests/                    # 单元测试 + 真实 OCR 集成测试
```

## 搜索导航首页（/）

- 多引擎搜索栏（百度 / Google / Bing / DuckDuckGo，可切换并记忆；输入纯网址回车直达）
- 书签格子：链接贴 + 文件夹（点开弹层查看、内部可继续添加），支持编辑 / 删除 / 归入文件夹；iOS 式文件夹交互——一个图标拖到另一个图标上悬停约半秒（或直接松手）自动聚拢合并成文件夹，文件夹剩不足 2 个图标时自动解散、独子顶回原位，文件夹不提供单独的新建按钮；展开 / 收起 / 合并 / 移出均带过渡动画
- 壁纸：本地上传图片（存 IndexedDB，不占 localStorage），或恢复内置渐变；默认渐变首屏
- 大号时钟 + 日期问候 + 天气徽标：天气显示在时钟日期旁的 `#weather-chip`，经后端 `/api/weather` 代理（上游 uapis.cn，IP 定位，服务端缓存 30 分钟；上游停服时只影响天气显示）
- 书签 / 引擎 / 壁纸配置全部保存在本地浏览器

## 专注计时器

- 番茄工作法：专注 / 短休息 / 长休息三模式自动轮换（每 4 个番茄进长休），时长可设置
- 时间戳算法计时，浏览器标签页切后台不漂移；标签标题实时显示剩余时间；刷新页面恢复进行中的计时
- 专注统计：今日 / 累计次数与时长 + 近 7 天柱状图（localStorage 按日聚合）
- 待办事项存 IndexedDB；音乐播放列表支持音频直链（mp3/m4a/ogg/wav）、YouTube、B 站视频（含 b23.tv 短链），视频类曲目走右下角视频小窗，链接解析与标题获取由后端 `/api/meta` 代理
- 完成提示音为 WebAudio 合成

## 网页阅读器（/reader）

入口仅放在文档工具页左侧第 4 个标签「纯文本预览」，不进全局顶部导航，保持低调。

- **网页抓取**：输入小说章节链接，服务端抓取后按段落密度评分提纯正文，剥离广告行 / 导航 / 评论区，自动识别上下章与目录链接；GBK / GB18030 编码自适应；简单反爬或动态渲染页可切浏览器模式（本地 Chromium 兜底，拦截内网请求与图片等重资源）
- **安全边界**：SSRF 防护——拒绝回环 / 内网 / 保留地址，302 重定向每一跳重新校验；DNS 解析放线程池执行，不阻塞其他页面
- **TXT 导入**：本地 TXT 自动分章，独立章节目录；支持全局粘贴 HTML / 纯文本清洗
- **阅读体验**：字体 / 行距 / 版宽 / 背景色与透明度自定义、自动滚动、老板键一键伪装（离窗隐身）、Document PiP / 弹窗 / 全屏去浏览器外壳；书架与书签存 IndexedDB
- **PWA**：manifest 含图标，可安装为独立窗口阅读

## 文档工具与开发工具

文档工具页采用开发工具同款左侧工作台，可在“图片转文档”和“Markdown 转换”之间切换；旧地址 `/convert`、`/markdown` 会自动跳转到 `/document`。

开发工具页内置时间戳转换、Base64 / URL / Hex / AES-GCM、文本 Diff、正则测试、UUID 批量生成、随机字符串生成和 JWT 解码。时间戳会按常见 10 位秒级和 13 位毫秒级格式自动识别。除特别说明外均仅在浏览器本地处理。

Markdown 转换页支持粘贴 / 上传 Markdown、上传本地图片、安全沙箱实时预览，并导出：

- **HTML**：单文件、内嵌 CSS 与图片、无 JavaScript
- **PDF**：A4 排版、中文字体、表格 / 代码 / 图片、本地生成
- 支持标题、列表、表格、围栏代码、引用、链接、图片等常用语法
- 远程图片不会被抓取；本地图片会内嵌进导出结果
- Markdown 内容上限 1MB（超限返回 400 中文错误提示）

HTML 转换页支持上传单个 HTML 文件或包含本地资源的文件夹，并导出：

- **PDF**：Playwright + 本地 Chromium 渲染，A4 分页并保留背景与 `@page` 样式
- **按页 PNG**：PDF 每页转为 2x PNG；多页自动打包 ZIP
- **整页长图**：1280px 宽完整网页截图
- **可视化预览与在线编辑**：提供安全沙箱预览（严格 CSP 拦截远程与非必要能力），支持直接在页面内点击与编辑文本（contenteditable + 运行时注入），编辑改动支持实时保存并重新生成导出结果
- 仅允许读取本次上传包内的 CSS / JS / 图片 / 字体；远程请求会被阻止并在结果中提示

## 测试

运行测试前请先安装开发与测试依赖：

```bash
cd backend
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest                    # 全部（含真实 OCR 集成测试）
SKIP_OCR=1 .venv/bin/python -m pytest -m "not integration"   # 仅结构/渲染器单测
SKIP_OCR=1 .venv/bin/python -m pytest tests/test_markdown.py   # Markdown 转换相关测试
SKIP_OCR=1 .venv/bin/python -m pytest tests/test_html.py       # HTML 转换相关测试
```

## 已知边界

- **表格识别面向有框线表格**（票据、表格截图的主流形态）；无框线表格会按普通文本处理。v2 计划接入视觉大模型引擎兜底（接口已在 `core/ocr/base.py` 预留，`OCR_ENGINE=llm` 切换）。
- **版面重建假定单栏**；多栏杂志类排版不在 v1 范围。
- 行首缩进 / 行距启发式分段对常规文档有效，极端排版可能分段偏差。

## v2 方向（预留）

- `llm_engine.py`：视觉大模型 OCR（GLM-4V / Qwen-VL 等 OpenAI 兼容接口），用于复杂版面与无框线表格
- 异步任务队列（当前为同步转换，单图秒级，个人使用足够）
- 识别结果在线编辑后再导出

## Linux 服务器部署

推荐工作流：**代码推到 Git 仓库，服务器拉取 + Docker Compose 一键部署**。
应用无数据库；OCR 模型随 pip 包内置，Chromium 在镜像构建期安装，单容器即可运行。

### 方式一：Git + Docker Compose（推荐）

本机推送（首次）：

```bash
# 在 GitHub/Gitee/自建 Git 上创建空仓库后：
git remote add origin <你的仓库地址>
git push -u origin main
```

服务器部署（一次性）：

```bash
# 1. 安装 Docker（已装跳过）
curl -fsSL https://get.docker.com | sh

# 2. 拉代码并启动
git clone <你的仓库地址> && cd tool-box
docker compose up -d --build

# 3. 开放端口（按需配置防火墙/安全组）
# 访问 http://服务器IP:8300（纯 HTTP 非安全上下文，部分浏览器 API 不可用；完整功能请配置 HTTPS，见「外网访问建议」）
```

日常更新：

```bash
git pull && docker compose up -d --build   # 代码更新后重建
docker compose logs -f                     # 看日志
docker compose down                        # 停止
```

说明：
- 转换的任务文件挂载在宿主机 `./data/`，容器重建不丢失；Linux 环境下宿主目录属主需与容器内非 root 用户 `appuser`（默认 UID 1000）匹配，可执行 `chown -R 1000:1000 ./data` 确保写权限
- 构建期会自动加载一次 OCR 模型做自检，依赖缺失会在 build 阶段暴露
- 内存建议 ≥ 3GB（OCR 模型常驻约 1~1.5GB，HTML 转换会另启动 Chromium）；单 worker 部署，多 worker 会复制多份模型
- 支持 x86_64 与 ARM64 服务器（onnxruntime/opencv 均有对应轮子）

### 方式二：无 Docker（systemd + venv）

```bash
git clone <你的仓库地址> && cd tool-box/backend
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Debian/Ubuntu 若 opencv 报 libGL/glib 缺失：
sudo apt install -y libglib2.0-0
```

创建 `/etc/systemd/system/tool-box.service`：

```ini
[Unit]
Description=ToolBox (FastAPI)
After=network.target

[Service]
WorkingDirectory=/opt/tool-box/backend
ExecStart=/opt/tool-box/backend/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8300
Restart=always
User=www-data

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now tool-box
```

### 外网访问建议

个人/内网使用可直接 `IP:8300`，但请注意：通过纯 HTTP 访问非 `localhost` 地址属于**不安全上下文（非 Secure Context）**，浏览器会禁用依赖安全上下文的能力——AES-GCM（`crypto.subtle`）、`crypto.randomUUID`、`navigator.clipboard`、Document PiP、PWA 安装等功能在 `http://服务器IP:8300` 下**不可用**，只有 `localhost` / `127.0.0.1` 或 HTTPS 才可用。如需完整功能或公网暴露，请前置 Nginx 配置 TLS 证书（HTTPS），并建议配置 Basic Auth 认证与请求频率限制（限流），防止被未授权访问或滥用：

```nginx
# 限流区域配置示例：单 IP 每秒限制 10 次请求
limit_req_zone $binary_remote_addr zone=toolbox_limit:10m rate=10r/s;

server {
    listen 443 ssl;
    http2 on;
    server_name 你的域名;

    ssl_certificate     /etc/nginx/certs/fullchain.pem;
    ssl_certificate_key /etc/nginx/certs/privkey.pem;

    client_max_body_size 100m;   # 与应用 30MB 单图限制留余量

    # 建议开启 Basic Auth
    # auth_basic "ToolBox Protected Area";
    # auth_basic_user_file /etc/nginx/.htpasswd;

    location / {
        limit_req zone=toolbox_limit burst=20 nodelay;
        proxy_pass http://127.0.0.1:8300;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}

# 可选：80 端口跳转 HTTPS
server {
    listen 80;
    server_name 你的域名;
    return 301 https://$host$request_uri;
}
```

## 已知边界（部署相关）

- JSON 工具全部在浏览器本地运行（Web Worker），服务器只承担静态文件分发，无压力
- 转换接口为同步处理，个人使用足够；高并发场景需引入任务队列（v2）
