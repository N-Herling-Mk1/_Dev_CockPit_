// dashboard.js -- live fleet grid + boot/drain controls
const grid = document.getElementById('fleet-grid');
const stat = document.getElementById('fleet-stat');

async function refresh() {
  let j;
  try {
    j = await (await fetch('/api/fleet/status')).json();
  } catch (e) {
    stat.textContent = 'status unreachable';
    return;
  }
  stat.textContent = `${j.up} / ${j.count} up`;
  grid.innerHTML = '';
  for (const g of j.ghosts) {
    const el = document.createElement('div');
    el.className = 'node ' + (g.up ? 'up' : 'down');
    el.innerHTML = `<div class="nm">${g.name.replace('SRTM_', '')}</div>` +
                   `<div class="ip">${g.ip}:${g.port}</div>`;
    grid.appendChild(el);
  }
}

document.getElementById('btn-start').addEventListener('click', async () => {
  const r = await fetch('/api/fleet/start', { method: 'POST' });
  const j = await r.json();
  stat.textContent = j.ok ? `booting (pid ${j.pid})…` : j.msg;
  setTimeout(refresh, 1500);
});

document.getElementById('btn-stop').addEventListener('click', async () => {
  const r = await fetch('/api/fleet/stop', { method: 'POST' });
  const j = await r.json();
  stat.textContent = j.ok ? 'draining…' : j.msg;
  setTimeout(refresh, 1500);
});

refresh();
setInterval(refresh, 4000);
