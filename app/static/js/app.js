// Подтверждение опасных действий и общие настройки графиков
document.addEventListener('submit', function (e) {
  const msg = e.target.getAttribute('data-confirm');
  if (msg && !window.confirm(msg)) { e.preventDefault(); }
});
if (window.Chart) {
  Chart.defaults.font.family = 'system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif';
  Chart.defaults.color = '#3d5052';
  Chart.defaults.plugins.legend.labels.boxWidth = 12;
}
window.PALETTE = ['#1f5f63', '#c8742a', '#2f8f8a', '#7a5aa6', '#b23b3b', '#6b8e23', '#4f7cac', '#a08b3c', '#8c8c8c'];
function rub(v) { return Number(v).toLocaleString('ru-RU', {maximumFractionDigits: 0}) + ' ₽'; }
