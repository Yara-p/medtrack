/* 医迹 service worker：只缓存 /static/ 下的静态文件（样式、脚本、图标、htmx、echarts）。
 * 页面、检查单图片、AI 助手、各种接口一律走网络，绝不缓存——里面是家人的医疗数据。
 * 离线打开页面时显示 /static/offline.html。改了缓存规则就把 VERSION 加一。 */
const VERSION = "v1";
const CACHE = "medtrack-static-" + VERSION;
const OFFLINE = "/static/offline.html";

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll([OFFLINE, "/static/icons/icon-192.png"])).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith("/static/")) {
    // 先用缓存，同时在后台更新（app.css 等没有版本号，下次打开就是新的）
    e.respondWith(
      caches.open(CACHE).then(async (cache) => {
        const hit = await cache.match(req);
        const fresh = fetch(req).then((res) => {
          if (res.ok) cache.put(req, res.clone());
          return res;
        }).catch(() => hit);
        return hit || fresh;
      })
    );
    return;
  }

  if (req.mode === "navigate") {
    // 页面：只走网络，不存；连不上服务器时给离线页
    e.respondWith(fetch(req).catch(() => caches.match(OFFLINE)));
  }
  // 其他请求（图片接口、HTMX、JSON）不拦截，浏览器照常请求，也不进缓存
});
