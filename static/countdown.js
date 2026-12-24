function tick() {
  for (const el of document.querySelectorAll("[data-starts]")) {
    const left = Math.floor((new Date(el.dataset.starts) - Date.now()) / 1000);
    if (left <= 0) { el.textContent = "Picks locked"; continue; }
    const d = Math.floor(left / 86400), h = Math.floor(left / 3600) % 24,
          m = Math.floor(left / 60) % 60, s = left % 60;
    el.textContent = `Picks lock in ${d}d ${h}h ${m}m ${s}s`;
  }
}
tick();
setInterval(tick, 1000);
