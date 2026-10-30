/* tool-box 前端共享工具库：提供消息提示、HTML 转义、容量格式化、本地存储/IndexedDB、通用导航与选项卡管理。 */
(function (global) {
  'use strict';

  /* ---------- 常量定义 ---------- */
  const DEFAULT_WALLPAPER_GRADIENT = 'linear-gradient(160deg, #1e2a4a 0%, #3b2f63 45%, #6b3f6e 100%)';
  const HOME_STORAGE_KEY = 'toolbox.home';
  const WALLPAPER_DB_NAME = 'toolboxHomeDB';

  const NAV_ITEMS = [
    { href: '/', key: 'home', label: '首页' },
    { href: '/document', key: 'document', label: '文档工具' },
    { href: '/json', key: 'json', label: 'JSON 工具' },
    { href: '/devtools', key: 'devtools', label: '开发工具' },
    { href: '/timer', key: 'timer', label: '专注计时器' },
  ];

  /* ---------- Toast 提示（统一 1600ms） ---------- */
  function toast(message, duration = 1600) {
    if (typeof document === 'undefined') return;
    document.querySelectorAll('.toast').forEach((el) => el.remove());
    const el = document.createElement('div');
    el.className = 'toast';
    el.textContent = message;
    el.style.cssText = 'position:fixed;bottom:30px;left:50%;transform:translateX(-50%);background:rgba(31,36,48,.92);color:#fff;font-size:13px;padding:9px 18px;border-radius:999px;z-index:99';
    document.body.appendChild(el);
    setTimeout(() => el.remove(), duration);
  }

  /* ---------- HTML 转义（转义 & < > " '） ---------- */
  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  /* ---------- 文件大小格式化 ---------- */
  function fmtSize(bytes) {
    if (bytes == null || isNaN(bytes)) return '';
    const n = Number(bytes);
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }

  /* ---------- localStorage 助手 ---------- */
  function loadStorage(key, fallback) {
    try {
      const val = JSON.parse(localStorage.getItem(key));
      return val ?? fallback;
    } catch {
      return fallback;
    }
  }

  function saveStorage(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {}
  }

  /* ---------- 安全 JSON 读取助手 ---------- */
  async function readJSON(response, fallback = '请求失败') {
    try {
      return await response.json();
    } catch (_) {
      return { detail: fallback };
    }
  }

  /* ---------- IndexedDB open/kv 封装 ---------- */
  function openIndexedDB(dbName = WALLPAPER_DB_NAME, storeName = 'kv', version = 1) {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(dbName, version);
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(storeName)) {
          req.result.createObjectStore(storeName);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  function idbGet(key, dbName = WALLPAPER_DB_NAME, storeName = 'kv') {
    return openIndexedDB(dbName, storeName).then((db) => new Promise((resolve, reject) => {
      const tx = db.transaction(storeName, 'readonly');
      const req = tx.objectStore(storeName).get(key);
      req.onsuccess = () => resolve(req.result ?? null);
      req.onerror = () => reject(req.error);
    }));
  }

  function idbSet(key, val, dbName = WALLPAPER_DB_NAME, storeName = 'kv') {
    return openIndexedDB(dbName, storeName).then((db) => new Promise((resolve, reject) => {
      const tx = db.transaction(storeName, 'readwrite');
      tx.objectStore(storeName).put(val, key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    }));
  }

  function idbDelete(key, dbName = WALLPAPER_DB_NAME, storeName = 'kv') {
    return openIndexedDB(dbName, storeName).then((db) => new Promise((resolve, reject) => {
      const tx = db.transaction(storeName, 'readwrite');
      tx.objectStore(storeName).delete(key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    }));
  }

  /* ---------- 导航高亮管理 ---------- */
  function renderNav(active, selector = 'nav.tabs') {
    if (typeof document === 'undefined') return;
    const nav = typeof selector === 'string' ? document.querySelector(selector) : selector;
    if (!nav) return;
    const links = nav.querySelectorAll('a');
    links.forEach((a) => {
      const href = a.getAttribute('href');
      const isActive = (href === active || (active === 'home' && href === '/') || href === `/${active}`);
      a.classList.toggle('active', !!isActive);
    });
  }

  /* ---------- 通用 Tab 切换封装 ---------- */
  function initTabs({
    container,
    tabSelector = '.tool-tab',
    order = [],
    defaultTool,
    paramName = 'tool',
    onSelect,
  } = {}) {
    if (typeof document === 'undefined') return { setTool: () => {} };
    const root = typeof container === 'string' ? document.querySelector(container) : container;
    if (!root) return { setTool: () => {} };
    const tabs = Array.from(root.querySelectorAll(tabSelector));
    const toolOrder = order.length ? order : tabs.map((t) => t.dataset.tool).filter(Boolean);
    const initialDefault = defaultTool || toolOrder[0] || '';

    function normalizeTool(val) {
      return toolOrder.includes(val) ? val : initialDefault;
    }

    function setTool(tool, options = {}) {
      const key = normalizeTool(tool);
      tabs.forEach((button) => {
        const selected = button.dataset.tool === key;
        button.classList.toggle('on', selected);
        button.setAttribute('aria-selected', String(selected));
        button.tabIndex = selected ? 0 : -1;
        const panelId = button.getAttribute('aria-controls');
        if (panelId) {
          const panel = document.getElementById(panelId);
          if (panel) panel.hidden = !selected;
        }
      });
      if (options.updateUrl !== false) {
        const params = new URLSearchParams(location.search);
        params.delete('tab');
        params.set(paramName, key);
        history.replaceState(null, '', `${location.pathname}?${params.toString()}${location.hash}`);
      }
      if (typeof onSelect === 'function') {
        onSelect(key);
      }
      return key;
    }

    root.addEventListener('click', (event) => {
      const button = event.target.closest(tabSelector);
      if (button) setTool(button.dataset.tool);
    });

    root.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
      const current = tabs.findIndex((button) => button.getAttribute('aria-selected') === 'true');
      const delta = ['ArrowRight', 'ArrowDown'].includes(event.key) ? 1 : -1;
      const next = tabs[(current + delta + tabs.length) % tabs.length];
      if (next) {
        setTool(next.dataset.tool);
        next.focus();
        event.preventDefault();
      }
    });

    document.addEventListener('keydown', (event) => {
      if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const index = Number(event.key) - 1;
      if (index >= 0 && index < toolOrder.length) {
        setTool(toolOrder[index]);
        event.preventDefault();
      }
    });

    const params = new URLSearchParams(location.search);
    const initial = normalizeTool(params.get(paramName) || params.get('tab'));
    setTool(initial, { updateUrl: false });

    return { setTool, normalizeTool };
  }

  /* ---------- 挂载全局 ---------- */
  global.DEFAULT_WALLPAPER_GRADIENT = DEFAULT_WALLPAPER_GRADIENT;
  global.HOME_STORAGE_KEY = HOME_STORAGE_KEY;
  global.WALLPAPER_DB_NAME = WALLPAPER_DB_NAME;
  global.NAV_ITEMS = NAV_ITEMS;
  global.toast = toast;
  global.escapeHtml = escapeHtml;
  global.fmtSize = fmtSize;
  global.loadStorage = loadStorage;
  global.saveStorage = saveStorage;
  global.readJSON = readJSON;
  global.openIndexedDB = openIndexedDB;
  global.idbGet = idbGet;
  global.idbSet = idbSet;
  global.idbDelete = idbDelete;
  global.renderNav = renderNav;
  global.initTabs = initTabs;

})(typeof window !== 'undefined' ? window : this);
