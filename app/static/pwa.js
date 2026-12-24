/* 注册 service worker（只缓存静态文件，见 /sw.js）。需要 HTTPS（或 localhost）才会生效。 */
if ("serviceWorker" in navigator && window.isSecureContext) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  });
}
