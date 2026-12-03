// BRUTALIST JS - Ghost Agency Dashboard

// Status indicator updates from /api/v1/metrics
function updateAgentStatus() {
    const countEl = document.querySelector('[data-agent-count]');
    const onlineEl = document.querySelector('[data-online-count]');
    const offlineEl = document.querySelector('[data-offline-count]');
    if (!countEl && !onlineEl && !offlineEl) {
        return;
    }

    fetch('/api/v1/metrics')
        .then(response => (response.ok ? response.json() : null))
        .then(data => {
            if (!data) return;
            const registered = data.agents_registered ?? 0;
            const total = data.agents_total ?? registered;
            if (countEl) countEl.textContent = total;
            if (onlineEl) onlineEl.textContent = registered;
            if (offlineEl) offlineEl.textContent = Math.max(0, total - registered);
        })
        .catch(() => {
            // Silently skip transient network errors during background poll
        });
}

setInterval(updateAgentStatus, 30000);

function openModal(id) {
    const el = document.getElementById(id);
    if (el) el.hidden = false;
}

function closeModal(id) {
    const el = document.getElementById(id);
    if (el) el.hidden = true;
}

document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
        document.querySelectorAll('.ga-modal:not([hidden])').forEach(el => {
            el.hidden = true;
        });
    }
});

function syncThemeLabel() {
    const btn = document.getElementById('theme-toggle-btn');
    if (!btn) return;
    btn.textContent = document.body.classList.contains('dark-mode') ? 'DARK MODE' : 'LIGHT MODE';
}

function toggleDarkMode() {
    document.body.classList.toggle('dark-mode');
    localStorage.setItem('darkMode', document.body.classList.contains('dark-mode'));
    syncThemeLabel();
}

document.addEventListener('DOMContentLoaded', function () {
    if (localStorage.getItem('darkMode') === 'true') {
        document.body.classList.add('dark-mode');
    }
    syncThemeLabel();
});
