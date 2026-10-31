/* ------------------------------------------------------------------
   Live monitoring page: camera status, detection feed and the manual
   check-in search.
------------------------------------------------------------------ */

(function () {
  const config = window.MONITOR_CONFIG || {};

  const camDot = document.getElementById('cam-dot');
  const camState = document.getElementById('cam-state');
  const feed = document.getElementById('detection-feed');
  const warning = document.getElementById('camera-warning');
  const cameraStream = document.getElementById('camera-stream');
  const feedPlaceholder = document.getElementById('feed-placeholder');
  const feedPlaceholderText = document.getElementById('feed-placeholder-text');
  const cameraToggle = document.getElementById('camera-toggle');
  const searchInput = document.getElementById('manual-search');
  const results = document.getElementById('manual-results');

  let lastEventKey = '';
  let searchTimer = null;
  let cameraStatus = {};
  let cameraActionPending = false;
  let streamActive = false;

  // ------------------------------------------------------- camera UI
  function showStream() {
    if (!cameraStream || streamActive) return;
    const base = cameraStream.dataset.src;
    if (!base) return;
    streamActive = true;
    cameraStream.src = base + '?t=' + Date.now();
    cameraStream.style.display = 'block';
    if (feedPlaceholder) feedPlaceholder.style.display = 'none';
  }

  function hideStream(message) {
    streamActive = false;
    if (cameraStream) {
      cameraStream.removeAttribute('src');
      cameraStream.style.display = 'none';
    }
    if (feedPlaceholder) feedPlaceholder.style.display = 'flex';
    if (feedPlaceholderText && message) feedPlaceholderText.textContent = message;
  }

  function updateCameraUi(status) {
    cameraStatus = status || {};
    const running = cameraStatus.running === true;
    const state = cameraStatus.camera || 'offline';
    const online = state === 'online';

    if (cameraToggle) {
      cameraToggle.disabled = cameraActionPending;
      if (!cameraActionPending) {
        cameraToggle.textContent = running ? 'Close Camera' : 'Open Camera';
        cameraToggle.className = 'btn small ' + (running ? 'danger' : 'primary');
      }
    }

    if (online) {
      showStream();
      if (warning) warning.style.display = 'none';
    } else if (running) {
      hideStream(cameraStatus.message || 'Waiting for the camera...');
      if (warning) {
        const busy = state === 'starting' || state === 'stopping';
        warning.style.display = busy ? 'none' : 'block';
        warning.textContent = (cameraStatus.message || 'Camera unavailable') +
          ' — the system keeps working, use the manual check-in below.';
      }
    } else {
      hideStream('Camera is closed. Click Open Camera to start.');
      if (warning) warning.style.display = 'none';
    }
  }

  async function toggleCamera() {
    if (!cameraToggle || cameraActionPending) return;
    const stopping = cameraStatus.running === true;
    const url = stopping ? config.cameraStopUrl : config.cameraStartUrl;
    if (!url) return;

    cameraActionPending = true;
    cameraToggle.disabled = true;
    cameraToggle.textContent = stopping ? 'Closing...' : 'Opening...';

    try {
      const response = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': config.csrfToken || ''
        },
        body: '{}'
      });
      const result = await response.json();
      if (!response.ok || result.ok === false) {
        throw new Error(result.error || 'Camera request failed');
      }
      cameraStatus = result;
      updateCameraUi(result);
      setTimeout(refreshStatus, 400);
    } catch (err) {
      announce({}, '✗ ' + (err.message || 'Camera request failed'), true);
      refreshStatus();
    } finally {
      cameraActionPending = false;
      if (cameraToggle) cameraToggle.disabled = false;
      updateCameraUi(cameraStatus);
    }
  }

  // ---------------------------------------------------------- status
  async function refreshStatus() {
    try {
      const response = await fetch(config.statusUrl, { cache: 'no-store' });
      const status = await response.json();

      document.getElementById('stat-faces').textContent = status.faces ?? 0;
      document.getElementById('stat-known').textContent = status.known_faces ?? 0;
      document.getElementById('stat-registry').textContent = status.registry_size ?? 0;
      document.getElementById('stat-fps').textContent = status.fps ?? 0;
      document.getElementById('stat-fps').title = (status.frames ?? 0) + ' frames processed';

      const online = status.camera === 'online';
      camDot.style.background = online ? 'var(--success)' : (status.running ? 'var(--warning, #f59e0b)' : 'var(--danger)');
      camState.textContent = status.message || status.camera || 'camera closed';

      updateCameraUi(status);
    } catch (err) {
      camDot.style.background = 'var(--danger)';
      camState.textContent = 'server unreachable';
    }
  }

  // ---------------------------------------------------------- events
  async function refreshEvents() {
    try {
      const response = await fetch(config.eventsUrl, { cache: 'no-store' });
      const data = await response.json();
      const events = data.events || [];

      if (!events.length) {
        // A new event clears the server-side feed. Reflect that here too,
        // otherwise the last rendered detections would stay on screen.
        if (lastEventKey !== '') {
          feed.innerHTML = '<div class="empty">Waiting for someone to walk past the camera...</div>';
          lastEventKey = '';
        }
        return;
      }

      const key = events[0].time + '|' + events[0].code;
      if (key === lastEventKey) return;
      lastEventKey = key;

      feed.innerHTML = '';

      events.forEach(function (event) {
        const item = document.createElement('div');
        item.className = 'feed-item';

        const time = new Date(event.time * 1000);
        const who = document.createElement('div');
        const whoName = document.createElement('div');
        whoName.className = 'who';
        whoName.textContent = event.fullname || '';
        const when = document.createElement('div');
        when.className = 'when';
        when.textContent = (event.code || '') + ' \u00b7 distance ' + event.distance + ' \u00b7 ' + time.toLocaleTimeString();
        who.appendChild(whoName);
        who.appendChild(when);
        const badge = document.createElement('span');
        badge.className = 'badge safe';
        badge.textContent = 'SAFE';
        item.appendChild(who);
        item.appendChild(badge);

        feed.appendChild(item);
      });

      announce(events[0]);
    } catch (err) { /* ignore */ }
  }

  // ---------------------------------------------------------- toast
  function announce(event, message, silent) {
    let toast = document.getElementById('live-toast');
    if (!toast) {
      toast = document.createElement('div');
      toast.id = 'live-toast';
      toast.className = 'toast';
      document.body.appendChild(toast);
    }
    toast.textContent = message || ('✓ ' + (event.fullname || 'Resident') + ' marked SAFE');
    toast.classList.add('show');
    setTimeout(function () { toast.classList.remove('show'); }, 4000);
    if (!silent) beep();
  }

  function beep() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const oscillator = ctx.createOscillator();
      const gain = ctx.createGain();
      oscillator.connect(gain);
      gain.connect(ctx.destination);
      oscillator.frequency.value = 880;
      gain.gain.setValueAtTime(0.08, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
      oscillator.start();
      oscillator.stop(ctx.currentTime + 0.35);
    } catch (err) { /* audio blocked */ }
  }

  // ---------------------------------------------------------- search
  async function runSearch() {
    const term = searchInput.value.trim();
    if (term.length < 2) {
      results.innerHTML = '<tr><td colspan="5" class="empty">Start typing to search the registry.</td></tr>';
      return;
    }

    try {
      const response = await fetch(config.searchUrl + '?q=' + encodeURIComponent(term));
      const people = await response.json();

      if (!people.length) {
        results.innerHTML = '<tr><td colspan="5" class="empty">No resident matches that search.</td></tr>';
        return;
      }

      results.innerHTML = '';
      people.forEach(function (person) {
        const row = document.createElement('tr');
        const tdId = document.createElement('td');
        tdId.textContent = person.resident_id || '';
        const tdName = document.createElement('td');
        tdName.textContent = person.fullname || '';
        const tdFam = document.createElement('td');
        tdFam.textContent = person.family_name || '-';
        const tdStatus = document.createElement('td');
        const sb = document.createElement('span');
        sb.className = 'badge ' + (person.status === 'SAFE' ? 'safe' : 'pending');
        sb.textContent = person.status || '';
        tdStatus.appendChild(sb);
        const tdAct = document.createElement('td');
        tdAct.className = 'actions';
        const btn = document.createElement('button');
        btn.className = 'btn small success';
        btn.setAttribute('data-id', person.id);
        btn.textContent = 'Mark Safe';
        tdAct.appendChild(btn);
        row.appendChild(tdId);
        row.appendChild(tdName);
        row.appendChild(tdFam);
        row.appendChild(tdStatus);
        row.appendChild(tdAct);
        results.appendChild(row);
      });
    } catch (err) {
      results.innerHTML = '<tr><td colspan="5" class="empty">Search failed.</td></tr>';
    }
  }

  if (searchInput) {
    searchInput.addEventListener('input', function () {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(runSearch, 250);
    });

    results.addEventListener('click', async function (event) {
      const button = event.target.closest('button[data-id]');
      if (!button) return;

      button.disabled = true;
      button.textContent = 'Saving...';

      try {
        const response = await fetch(config.checkinUrl, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': config.csrfToken || ''
          },
          body: JSON.stringify({ resident_id: button.dataset.id })
        });
        const result = await response.json();
        const row = button.closest('tr');
        const name = row && row.children[1] ? row.children[1].textContent.trim() : 'Resident';

        if (result.ok) {
          const wasNew = result.created !== false;
          button.textContent = wasNew ? 'SAFE ✓' : 'Already SAFE';
          button.classList.remove('success');
          button.classList.add('safe');
          announce({}, wasNew ? null : '✓ ' + name + ' was already marked SAFE');
          setTimeout(runSearch, 800);
        } else {
          button.disabled = false;
          button.textContent = 'Mark Safe';
          announce({}, '✗ ' + (result.error || 'Check-in failed'), true);
        }
      } catch (err) {
        button.disabled = false;
        button.textContent = 'Mark Safe';
        announce({}, '✗ Check-in failed - server unreachable', true);
      }
    });
  }

  if (cameraStream) {
    cameraStream.addEventListener('error', function () {
      streamActive = false;
      cameraStream.style.display = 'none';
      if (feedPlaceholder) feedPlaceholder.style.display = 'flex';
      if (feedPlaceholderText && cameraStatus.camera === 'online') {
        feedPlaceholderText.textContent = 'Waiting for the camera picture...';
      }
    });
  }

  if (cameraToggle) {
    cameraToggle.addEventListener('click', toggleCamera);
  }

  refreshStatus();
  refreshEvents();
  setInterval(refreshStatus, 2000);
  setInterval(refreshEvents, 2000);
})();
