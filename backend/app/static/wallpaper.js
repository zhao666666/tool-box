/* 工具页壁纸同步：首页上传的壁纸（toolboxHomeDB / toolbox.home 配置）自动铺到本页底层。
   默认壁纸也同步首页的深色渐变，保证玻璃导航在所有页面背后看到同一底色。 */
(async () => {
  const DEFAULT_GRADIENT = window.DEFAULT_WALLPAPER_GRADIENT || 'linear-gradient(160deg, #1e2a4a 0%, #3b2f63 45%, #6b3f6e 100%)';
  const STORAGE_KEY = window.HOME_STORAGE_KEY || 'toolbox.home';

  let cfg = null;
  if (typeof loadStorage === 'function') {
    cfg = loadStorage(STORAGE_KEY, null);
  } else {
    try { cfg = JSON.parse(localStorage.getItem(STORAGE_KEY)); } catch {}
  }
  const type = cfg?.wallpaper?.type || 'default';

  const apply = (value) => {
    document.body.classList.add('wp-on');
    document.body.style.setProperty('--wp', value);
  };

  if (type !== 'image') {
    apply(DEFAULT_GRADIENT);
    return;
  }

  let val = null;
  if (typeof idbGet === 'function') {
    val = await idbGet('wallpaper').catch(() => null);
  } else {
    const db = await new Promise((res) => {
      const q = indexedDB.open(window.WALLPAPER_DB_NAME || 'toolboxHomeDB', 1);
      q.onupgradeneeded = () => { if (!q.result.objectStoreNames.contains('kv')) q.result.createObjectStore('kv'); };
      q.onsuccess = () => res(q.result);
      q.onerror = () => res(null);
    });
    if (db) {
      val = await new Promise((res) => {
        const tx = db.transaction('kv', 'readonly');
        const rq = tx.objectStore('kv').get('wallpaper');
        rq.onsuccess = () => res(rq.result ?? null);
        rq.onerror = () => res(null);
      });
    }
  }

  if (!val) {
    apply(DEFAULT_GRADIENT);
    return;
  }

  let url;
  if (val instanceof Blob) url = URL.createObjectURL(val);
  else if (typeof val === 'string' && val.startsWith('data:')) url = val;  // 旧版 dataURL 兼容
  else {
    apply(DEFAULT_GRADIENT);
    return;
  }
  apply(`url("${url}")`);
})();
