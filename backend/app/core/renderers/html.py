"""本地 HTML 文档渲染：Playwright 导出 PDF / PNG。"""
from __future__ import annotations

import logging
import mimetypes
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Callable
from urllib.parse import unquote, urlsplit

import fitz
from playwright.sync_api import Route, TimeoutError as PlaywrightTimeoutError, sync_playwright

logger = logging.getLogger(__name__)

MAX_FILES = 100
MAX_FILE_SIZE = 20 * 1024 * 1024
MAX_TOTAL_SIZE = 100 * 1024 * 1024
LOCAL_ORIGIN = "https://local.invalid"
_HTML_SUFFIXES = {".html", ".htm"}
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_INTERNAL_PREFIXES = ("data:", "blob:", "about:blank")


class HtmlValidationError(ValueError):
    """上传内容或路径不合法。"""


class HtmlRendererUnavailable(RuntimeError):
    """本机尚未安装 Chromium。"""


@dataclass
class HtmlFiles:
    source_dir: Path
    entry: Path


@dataclass
class HtmlRenderResult:
    data: bytes
    extension: str
    page_count: int
    warnings: tuple[str, ...]


def _pick_entry(html_files: list[str]) -> str:
    """选入口：index.html / index.htm 优先且偏向根目录；多个时告警（歧义）。"""
    for name in ("index.html", "index.htm"):
        candidates = [path for path in html_files if Path(path).name.lower() == name]
        if not candidates:
            continue
        entry = next((path for path in candidates if len(PurePosixPath(path).parts) == 1),
                     candidates[0])
        if len(candidates) > 1:
            logger.warning("检测到 %d 个 %s（多个目录各有入口），已选择 %s",
                           len(candidates), name, entry)
        return entry
    if len(html_files) > 1:
        raise HtmlValidationError("检测到多个 HTML 入口；请上传文件夹根目录 index.html，或仅上传一个 HTML")
    return html_files[0]


def save_html_files(uploads: list[tuple[str, bytes]], target_dir: Path) -> HtmlFiles:
    """校验并重建相对目录；uploads 为 (上传路径, 文件内容)。"""
    if not uploads:
        raise HtmlValidationError("请至少上传一个 HTML 文件")
    if len(uploads) > MAX_FILES:
        raise HtmlValidationError(f"文件数量不能超过 {MAX_FILES} 个")
    if any(not path.strip() for path, _ in uploads):
        raise HtmlValidationError("文件路径不能为空")

    normalized: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    total = 0
    for raw_path, data in uploads:
        path = raw_path.replace("\\", "/").strip()
        posix = PurePosixPath(path)
        if posix.is_absolute() or _DRIVE_RE.match(path) or ".." in posix.parts:
            raise HtmlValidationError(f"非法文件路径：{raw_path}")
        parts = [part for part in posix.parts if part not in (".", "")]
        if not parts:
            raise HtmlValidationError(f"非法文件路径：{raw_path}")
        rel = PurePosixPath(*parts)
        rel_text = rel.as_posix()
        if rel_text in seen:
            raise HtmlValidationError(f"文件路径重复：{rel_text}")
        if len(data) > MAX_FILE_SIZE:
            raise HtmlValidationError(f"文件 {rel_text} 超过 20MB 限制")
        total += len(data)
        if total > MAX_TOTAL_SIZE:
            raise HtmlValidationError("文件总大小超过 100MB 限制")
        seen.add(rel_text)
        normalized.append((rel_text, data))

    # folder input 常见形态是 root/index.html；去掉共同首目录，让相对引用从根开始。
    first_parts = [PurePosixPath(path).parts for path, _ in normalized]
    common = first_parts[0][0] if all(len(parts) > 1 and parts[0] == first_parts[0][0] for parts in first_parts) else None
    if common is not None:
        normalized = [(PurePosixPath(*PurePosixPath(path).parts[1:]).as_posix(), data)
                      for path, data in normalized]

    html_files = [path for path, _ in normalized if PurePosixPath(path).suffix.lower() in _HTML_SUFFIXES]
    if not html_files:
        raise HtmlValidationError("请上传 .html 或 .htm 入口文件")
    entry = _pick_entry(html_files)

    source_dir = target_dir / "source"
    for path, data in normalized:
        destination = source_dir / Path(*PurePosixPath(path).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    return HtmlFiles(source_dir=source_dir, entry=Path(*PurePosixPath(entry).parts))


def _blocked(route: Route, warnings: set[str], reason: str) -> None:
    warnings.add(reason)
    route.abort()


def _local_file(url: str, source_dir: Path) -> Path | None:
    parsed = urlsplit(url)
    if parsed.netloc != "local.invalid":
        return None
    parts = [unquote(part) for part in parsed.path.split("/") if part not in ("", ".")]
    if ".." in parts:
        return None
    candidate = (source_dir.joinpath(*parts)).resolve()
    try:
        candidate.relative_to(source_dir.resolve())
    except ValueError:
        return None
    return candidate


def _route_local(source_dir: Path, warnings: set[str]) -> Callable[[Route], None]:
    def handler(route: Route) -> None:
        url = route.request.url
        if url.startswith(_INTERNAL_PREFIXES):
            route.continue_()
            return
        candidate = _local_file(url, source_dir) if url.startswith(f"{LOCAL_ORIGIN}/") else None
        if candidate is None:
            _blocked(route, warnings, f"已阻止非上传包资源：{url[:300]}")
            return
        if not candidate.is_file():
            warnings.add(f"上传包内资源不存在：{candidate.relative_to(source_dir)}")
            route.fulfill(status=404, body="Not found")
            return
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if content_type.startswith("text/"):
            content_type += "; charset=utf-8"
        route.fulfill(status=200, content_type=content_type, body=candidate.read_bytes())
    return handler


def _pdf_to_pages(pdf: bytes, stem: str) -> tuple[bytes, str, int]:
    with fitz.open(stream=pdf, filetype="pdf") as document:
        if document.page_count == 1:
            return document[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes("png"), "png", 1
        output = BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for index, page in enumerate(document, start=1):
                png = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes("png")
                archive.writestr(f"{stem}-{index:03d}.png", png)
        return output.getvalue(), "zip", document.page_count


# Chromium 每请求冷启动约 0.5-2s；Playwright sync API 不能跨线程使用
# （FastAPI 同步端点跑在线程池），用单线程执行器串行渲染并在该线程内
# 常驻 playwright/browser，异常时销毁、下次请求重建。
_render_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chromium")
_session: dict[str, object] = {"playwright": None, "browser": None}


def _translate_render_error(exc: Exception) -> None:
    """把 Playwright 底层异常翻译为对外错误并抛出。"""
    message = str(exc)
    if "Executable doesn't exist" in message or "playwright install" in message.lower():
        raise HtmlRendererUnavailable("Chromium 未安装，请先执行 python -m playwright install chromium") from exc
    raise RuntimeError(f"HTML 渲染失败：{exc}") from exc


def _get_browser():
    browser = _session["browser"]
    if browser is not None:
        return browser
    playwright = sync_playwright().start()
    try:
        browser = playwright.chromium.launch(headless=True, args=("--disable-dev-shm-usage",))
    except Exception:
        playwright.stop()
        raise
    _session["playwright"], _session["browser"] = playwright, browser
    return browser


def _drop_browser() -> None:
    """销毁常驻会话（仅渲染线程内调用）。"""
    browser, _session["browser"] = _session["browser"], None
    playwright, _session["playwright"] = _session["playwright"], None
    if browser is not None:
        try:
            browser.close()
        except Exception:
            pass
    if playwright is not None:
        try:
            playwright.stop()
        except Exception:
            pass


def _render_once(files: HtmlFiles, output_format: str, stem: str) -> HtmlRenderResult:
    """常驻渲染线程内的单次渲染；失败即销毁会话，避免坏状态传染后续请求。"""
    warnings: set[str] = set()
    try:
        browser = _get_browser()
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            service_workers="block",
        )
    except Exception as exc:
        _drop_browser()
        raise _translate_render_error(exc) from exc
    try:
        context.route("**/*", _route_local(files.source_dir, warnings))
        page = context.new_page()
        try:
            page.goto(f"{LOCAL_ORIGIN}/{files.entry.as_posix()}", wait_until="load", timeout=30_000)
        except PlaywrightTimeoutError:
            warnings.add("页面 load 超时，已按当前渲染结果继续导出")
        try:
            page.evaluate("document.fonts ? document.fonts.ready.then(() => true) : true")
        except Exception:
            warnings.add("字体加载状态检查失败，已继续导出")
        try:
            page.wait_for_load_state("networkidle", timeout=1_500)
        except PlaywrightTimeoutError:
            pass

        if output_format == "long_png":
            data = page.screenshot(full_page=True, type="png")
            return HtmlRenderResult(data, "png", 1, tuple(sorted(warnings)))

        pdf = page.pdf(
            format="A4",
            print_background=True,
            prefer_css_page_size=True,
        )
        if output_format == "pdf":
            with fitz.open(stream=pdf, filetype="pdf") as document:
                page_count = document.page_count
            return HtmlRenderResult(pdf, "pdf", page_count, tuple(sorted(warnings)))
        data, extension, page_count = _pdf_to_pages(pdf, stem)
        return HtmlRenderResult(data, extension, page_count, tuple(sorted(warnings)))
    except Exception as exc:
        _drop_browser()
        raise _translate_render_error(exc) from exc
    finally:
        try:
            context.close()
        except Exception:
            pass


def render_html(files: HtmlFiles, output_format: str, stem: str = "document") -> HtmlRenderResult:
    """渲染入口 HTML；output_format: pdf / png / long_png。"""
    try:
        return _render_pool.submit(_render_once, files, output_format, stem).result()
    except HtmlRendererUnavailable:
        raise  # Chromium 未安装，重试同样失败
    except Exception:
        # 常驻会话可能因浏览器崩溃等外部原因失效：重建后重试一次
        return _render_pool.submit(_render_once, files, output_format, stem).result()


# Injected only into the visual preview iframe; serialization removes every node marked below.
EDITOR_RUNTIME = r"""(() => {
  const MARK = 'data-toolbox-editor-runtime';
  let selected = null;
  let hiddenSeq = 0;
  let ghosts = false;
  const style = document.createElement('style');
  style.setAttribute(MARK, '');
  style.textContent = '[data-toolbox-selected]{outline:2px solid #4f6ef7!important;outline-offset:2px!important}'
    + '[data-toolbox-ghost]{opacity:.35!important;outline:2px dashed #d97706!important;outline-offset:2px!important}';
  document.head.appendChild(style);

  const send = (message) => window.parent.postMessage({source:'toolbox-html-editor', ...message}, '*');
  const describe = (element) => ({
    tag: element.tagName.toLowerCase(),
    isImage: element.tagName.toLowerCase() === 'img',
    isText: !!(element.textContent || "").trim(),
    text: element.textContent,
    isHidden: element.hasAttribute('data-toolbox-hidden'),
  });
  const hiddenItems = () => Array.from(document.querySelectorAll('[data-toolbox-hidden]')).map((node) => ({
    id: node.getAttribute('data-toolbox-hidden') || '',
    tag: node.tagName.toLowerCase(),
    text: (node.textContent || '').trim().slice(0, 30),
  }));
  const sendSelected = () => {
    if (!selected) {
      send({type:'state', hidden: hiddenItems()});
      return;
    }
    send({type:'selected', ...describe(selected), hidden: hiddenItems()});
  };
  function unhideNode(node) {
    node.removeAttribute('data-toolbox-hidden');
    node.removeAttribute('data-toolbox-ghost');
    node.style.display = node.__toolboxDisplay || '';
  }
  function applyGhosts() {
    document.querySelectorAll('[data-toolbox-hidden]').forEach((node) => {
      if (ghosts) {
        node.style.display = node.__toolboxDisplay || '';
        node.setAttribute('data-toolbox-ghost', '');
      } else {
        node.removeAttribute('data-toolbox-ghost');
        node.style.display = 'none';
      }
    });
  }

  // 上次会话保存的隐藏标记在刷新后延续（见 serialize），续编 id 让列表稳定
  document.querySelectorAll('[data-toolbox-hidden]').forEach((node) => {
    hiddenSeq = Math.max(hiddenSeq, Number(node.getAttribute('data-toolbox-hidden')) || 0);
  });

  // 原本就是 contenteditable=true 的节点先打标，序列化时据实保留
  document.querySelectorAll('[contenteditable="true"]').forEach((node) => {
    node.setAttribute('data-toolbox-original-contenteditable', 'true');
  });

  function select(element) {
    if (selected === element) {
      // 占位模式下再次点击已选中的隐藏元素也要上报，父页面才能刷新隐藏状态
      sendSelected();
      return;
    }
    if (selected && selected.hasAttribute('data-toolbox-focus')) {
      if (selected.__toolboxTabIndex === null) selected.removeAttribute('tabindex');
      else selected.setAttribute('tabindex', selected.__toolboxTabIndex);
      selected.removeAttribute('data-toolbox-focus');
    }
    if (selected) selected.removeAttribute('data-toolbox-selected');
    selected = element;
    element.setAttribute('data-toolbox-selected', '');
    if (element.getAttribute('contenteditable') === 'true') {
      element.setAttribute('data-toolbox-original-contenteditable', 'true');
    }
    element.setAttribute('contenteditable', 'true');
    element.__toolboxTabIndex = element.getAttribute('tabindex');
    element.setAttribute('data-toolbox-focus', '');
    element.tabIndex = -1;
    element.focus();
    send({type:'selected', ...describe(element)});
  }

  document.addEventListener('click', (event) => {
    if (event.__toolboxToolbar) return;
    const element = event.target.closest?.('body *');
    if (!element) return;
    event.preventDefault();
    event.stopPropagation();
    select(element);
  }, true);

  document.addEventListener('input', () => send({type:'changed', hidden: hiddenItems()}), true);
  window.addEventListener('message', (event) => {
    if (event.source !== window.parent) return;
    const data = event.data || {};
    if (data.target !== 'toolbox-html-editor') return;
    if (data.type === 'command') {
      const command = data.command;
      // 管理隐藏元素的命令不依赖当前选中（隐藏的元素点不到，恢复必须走这里）
      if (command === 'toggleGhosts') {
        ghosts = !!data.value;
        applyGhosts();
        send({type:'state', hidden: hiddenItems()});
        return;
      }
      if (command === 'unhideAll') {
        document.querySelectorAll('[data-toolbox-hidden]').forEach(unhideNode);
        send({type:'changed', hidden: hiddenItems()});
        sendSelected();
        return;
      }
      if (command === 'unhide' && data.value) {
        const id = String(data.value).replace(/[^0-9]/g, '');
        const node = id && document.querySelector(`[data-toolbox-hidden="${id}"]`);
        if (node) unhideNode(node);
        send({type:'changed', hidden: hiddenItems()});
        sendSelected();
        return;
      }
      if (!selected) return;
      selected.focus();
      if (command === 'bold') selected.style.fontWeight = selected.style.fontWeight === 'bold' ? '' : 'bold';
      if (command === 'italic') selected.style.fontStyle = selected.style.fontStyle === 'italic' ? '' : 'italic';
      if (command === 'setText') selected.textContent = data.value ?? '';
      if (['left', 'center', 'right'].includes(command)) selected.style.textAlign = command;
      if (command === 'fontSize' && data.value) selected.style.fontSize = `${data.value}px`;
      if (command === 'color' && data.value) selected.style.color = data.value;
      if (command === 'hide') {
        if (selected.hasAttribute('data-toolbox-hidden')) unhideNode(selected);
        else {
          selected.__toolboxDisplay = selected.style.display;
          selected.setAttribute('data-toolbox-hidden', String(++hiddenSeq));
          if (ghosts) selected.setAttribute('data-toolbox-ghost', '');
          else selected.style.display = 'none';
        }
      }
      if (command === 'delete') {
        selected.remove();
        selected = null;
      }
      if (command === 'replaceImage' && data.value) selected.src = data.value;
      send({type:'changed', hidden: hiddenItems()});
      // 隐藏/取消隐藏后同步选中状态，父页面据此更新“隐藏/取消隐藏”按钮文案
      if (command === 'hide') sendSelected();
    }
    if (data.type === 'serialize' && data.requestId) {
      // 克隆会丢掉 JS 属性，先在活 DOM 上还原当前选中元素的 tabindex，克隆结果才是原始值
      if (selected && selected.hasAttribute('data-toolbox-focus')) {
        if (selected.__toolboxTabIndex === null) selected.removeAttribute('tabindex');
        else selected.setAttribute('tabindex', selected.__toolboxTabIndex);
      }
      const clone = document.documentElement.cloneNode(true);
      clone.querySelectorAll(`[${MARK}]`).forEach((node) => node.remove());
      // 全量清理选中/聚焦标记：切换选中过的元素也会留下这些属性
      clone.querySelectorAll('[data-toolbox-selected]').forEach((node) => {
        node.removeAttribute('data-toolbox-selected');
        node.removeAttribute('data-toolbox-focus');
      });
      // 隐藏标记保留（保存/刷新后管理列表延续），但统一为 display:none 并剔除占位标记，
      // 保证无论占位模式是否开着，导出结果里隐藏元素都是真隐藏
      clone.querySelectorAll('[data-toolbox-hidden]').forEach((node) => {
        node.style.display = 'none';
        node.removeAttribute('data-toolbox-ghost');
      });
      clone.querySelectorAll('[contenteditable="true"]').forEach((node) => {
        // 据实恢复：原本可编辑的保留标记位并还原，编辑器临时加的直接删除
        if (node.getAttribute('data-toolbox-original-contenteditable') === 'true') {
          node.removeAttribute('data-toolbox-original-contenteditable');
        } else {
          node.removeAttribute('contenteditable');
        }
      });
      clone.querySelectorAll('[data-toolbox-original-contenteditable]').forEach((node) => {
        node.removeAttribute('data-toolbox-original-contenteditable');
      });
      send({type:'serialized', requestId:data.requestId, html:`<!DOCTYPE html>\n${clone.outerHTML}`});
    }
  });
  // 初始上报隐藏列表（刷新后从保留的标记恢复）
  send({type:'state', hidden: hiddenItems()});
})();"""


def inject_editor_runtime(html: str) -> str:
    """Append the visual editor runtime without changing the source document."""
    script = f'<script data-toolbox-editor-runtime="">{EDITOR_RUNTIME}</script>'
    match = re.search(r"</body\s*>|</html>", html, flags=re.IGNORECASE)
    if match:
        start = match.start()
        return html[:start] + script + html[start:]
    return html + script

