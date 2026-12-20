/*
 * 迷迭香桌宠缩放控制：只改变前端显示比例，不参与爬虫逻辑。
 * 范围 80%–150%，默认 100%，选择会保存在浏览器 localStorage。
 */
(() => {
  const range = document.getElementById("petScale");
  const output = document.getElementById("petScaleValue");
  if (!range || !output) return;

  const KEY = "crawler-pet-scale-v1";
  const MIN = 80;
  const MAX = 150;
  const clamp = value => Math.min(MAX, Math.max(MIN, Math.round(Number(value) / 5) * 5));

  function apply(scale, persist) {
    const safe = clamp(scale);
    document.documentElement.style.setProperty("--pet-scale", String(safe / 100));
    range.value = String(safe);
    output.textContent = `${safe}%`;
    if (persist) {
      try {
        localStorage.setItem(KEY, String(safe));
      } catch {
        /* 隐私模式下忽略存储失败 */
      }
    }
  }

  let saved = 100;
  try {
    const raw = localStorage.getItem(KEY);
    if (raw !== null) {
      const stored = Number(raw);
      if (Number.isFinite(stored)) saved = clamp(stored);
    }
  } catch {
    /* 忽略存储读取失败 */
  }
  apply(saved, false);
  range.addEventListener("input", () => apply(range.value, true));
})();
