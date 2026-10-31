/* ------------------------------------------------------------------
   Live monitoring page: local server camera, online browser camera,
   camera status, detection feed and the manual check-in search.
------------------------------------------------------------------ */

(function () {
  const config = window.MONITOR_CONFIG || {};

  const camDot = document.getElementById('cam-dot');
  const camState = document.getElementById('cam-state');
  const feed = document.getElementById('detection-feed');
  const warning = document.getElementById('camera-warning');
  const cameraStream = document.getElementById('camera-stream');
  const browserVideo = document.getElementById('browser-video');
  const browserOverlay = document.getElementById('browser-overlay');
  const feedPlaceholder = document.getElementById('feed-placeholder');
  const feedPlaceholderText = document.getElementById('feed-placeholder-text');
  const cameraToggle = document.getElementById('camera-toggle');
  const cameraSource = document.getElementById('camera-source');
  const cameraDevice = document.getElementById('camera-device');
  const cameraHelp = document.getElementById('camera-help');
  const searchInput = document.getElementById('manual-search');
  const results = document.getElementById('manual-results');

  let lastEventKey = '';
  let searchTimer = null;
  let cameraStatus = {};
  let cameraActionPending = false;
  let streamActive = false;

  let browserActive = false;
  let mediaStream = null;
  let captureTimer = null;
  let frameInFlight = false;
  let browserWarning = '';
  const captureCanvas = document.createElement('canvas');

  // ------------------------------------------------------- camera UI
  function cameraMode() {
    return cameraSource ? cameraSource.value : 'browser';
  }

  function fetchWithTimeout(url, options, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(function () { controller.abort(); }, timeoutMs);
    return fetch(url, Object.assign({}, options, { signal: controller.signal }))
      .finally(function () { clearTimeout(timer); });
  }

  function setPlaceholder(message) {
    if (feedPlaceholder) feedPlaceholder.style.display = 'flex';
    if (feedPlaceholderText && message) feedPlaceholderText.textContent = message;
  }

  function showServerStream() {
    if (!cameraStream || streamActive || cameraMode() !== 'server') return;
    const base = cameraStream.dataset.src;
    if (!base) return;
    streamActive = true;
    cameraStream.src = base + '?t=' + Date.now();
    cameraStream.style.display = 'block';
    if (feedPlaceholder) feedPlaceholder.style.display = 'none';
  }

  function hideServerStream(message) {
    streamActive = false;
    if (cameraStream) {
      cameraStream.removeAttribute('src');
      cameraStream.style.display = 'none';
    }
    if (cameraMode() === 'server') setPlaceholder(message);
  }

  function showBrowserVideo() {
    if (browserVideo) browserVideo.style.display = 'block';
    if (browserOverlay) browserOverlay.style.display = 'block';
    if (feedPlaceholder) feedPlaceholder.style.display = 'none';
  }

  function hideBrowserVideo(message) {
    if (browserVideo) browserVideo.style.display = 'none';
    if (browserOverlay) browserOverlay.style.display = 'none';
    clearOverlay();
    if (cameraMode() === 'browser') setPlaceholder(message);
  }

  function showWarning(message) {
    if (!warning) return;
    warning.style.display = message ? 'block' : 'none';
    warning.textContent = message || '';
  }

  function updateCameraUi(status) {
    cameraStatus = status || {};
    const mode = cameraMode();
    const serverRunning = cameraStatus.running === true && mode === 'server';
    const active = mode === 'browser' ? browserActive : serverRunning;

    if (cameraToggle) {
      cameraToggle.disabled = cameraActionPending;
      if (!cameraActionPending) {
        cameraToggle.textContent = active ? 'Close Camera' : 'Open Camera';
        cameraToggle.className = 'btn small ' + (active ? 'danger' : 'primary');
      }
    }

    if (cameraDevice) {
      cameraDevice.disabled = mode !== 'browser' || cameraActionPending;
    }

    if (cameraHelp) {
      cameraHelp.textContent = mode === 'browser'
        ? 'Use your own camera over the internet. The browser lists cameras by name; choose the laptop camera or the USB webcam from the list.'
        : 'Use the camera attached to the server PC. This is the original local kiosk mode.';
    }

    if (mode === 'browser') {
      hideServerStream();
      if (browserActive) {
        showBrowserVideo();
        showWarning(browserWarning);
      } else {
        hideBrowserVideo('Browser camera is closed. Click Open Camera to start.');
        showWarning(browserWarning);
      }
      return;
    }

    hideBrowserVideo();
    showWarning('');
    if (cameraStatus.camera === 'online' && serverRunning) {
      showServerStream();
    } else if (serverRunning) {
      hideServerStream(cameraStatus.message || 'Waiting for the camera...');
      showWarning(
        (cameraStatus.message || 'Camera unavailable') +
        ' - the system keeps working, use the manual check-in below.'
      );
    } else {
      hideServerStream('Camera is closed. Click Open Camera to start.');
    }
  }

  function updateStats(status) {
    const set = function (id, value) {
      const node = document.getElementById(id);
      if (node) node.textContent = value ?? 0;
    };
    set('stat-faces', status.faces ?? 0);
    set('stat-known', status.known_faces ?? 0);
    set('stat-registry', status.registry_size ?? 0);
    set('stat-fps', status.fps ?? 0);
    const fps = document.getElementById('stat-fps');
    if (fps) fps.title = (status.frames ?? 0) + ' frames processed';
  }

  function updateTopStatus(status) {
    if (!camDot || !camState) return;
    const mode = cameraMode();
    const online = mode === 'browser' ? browserActive : status.camera === 'online';
    const busy = status.camera === 'starting' || status.camera === 'stopping';
    camDot.style.background = online
      ? 'var(--success)'
      : (busy ? 'var(--warning, #f59e0b)' : 'var(--danger)');

    if (mode === 'browser') {
      camState.textContent = browserActive
        ? (status.message || 'browser camera live')
        : 'browser camera closed';
    } else {
      camState.textContent = status.message || status.camera || 'camera closed';
    }
  }

  // --------------------------------------------------- local server cam
  async function toggleServerCamera() {
    if (cameraActionPending) return;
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

  // ------------------------------------------------------ browser cam
  async function refreshDeviceList(preferredId) {
    if (!cameraDevice || !navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const cameras = devices.filter(function (device) {
        return device.kind === 'videoinput';
      });

      cameraDevice.innerHTML = '';
      cameraDevice.appendChild(new Option('Default camera', ''));
      cameras.forEach(function (device, index) {
        const label = device.label
          ? 'Camera ' + index + ' - ' + device.label
          : 'Camera ' + index;
        cameraDevice.appendChild(new Option(label, device.deviceId));
      });

      if (preferredId && cameras.some(function (device) {
        return device.deviceId === preferredId;
      })) {
        cameraDevice.value = preferredId;
      }
    } catch (err) { /* device labels need permission */ }
  }

  async function startBrowserCamera() {
    if (cameraActionPending) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('This browser cannot access a camera. Use HTTPS and a modern browser.');
    }
    if (!window.isSecureContext && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
      throw new Error('Camera access requires HTTPS. Open the site through the secure online address.');
    }

    cameraActionPending = true;
    cameraToggle.disabled = true;
    cameraToggle.textContent = 'Opening...';
    browserWarning = '';

    const selectedId = cameraDevice ? cameraDevice.value : '';
    const videoConstraints = {
      width: { ideal: 640 },
      height: { ideal: 480 },
      frameRate: { ideal: 15, max: 30 }
    };
    if (selectedId) {
      videoConstraints.deviceId = { exact: selectedId };
    } else {
      videoConstraints.facingMode = 'user';
    }

    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        video: videoConstraints,
        audio: false
      });

      if (!browserVideo) throw new Error('Camera preview is missing from the page.');
      browserVideo.srcObject = mediaStream;
      await browserVideo.play();

      const track = mediaStream.getVideoTracks()[0];
      const settings = track && track.getSettings ? track.getSettings() : {};
      const label = (track && track.label) || 'Browser camera';

      const response = await fetch(config.browserStartUrl, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': config.csrfToken || ''
        },
        body: JSON.stringify({ label: label })
      });
      const result = await response.json().catch(function () { return {}; });
      if (!response.ok || result.ok === false) {
        throw new Error(result.error || 'Could not register the browser camera.');
      }

      browserActive = true;
      cameraStatus = result;
      await refreshDeviceList(settings.deviceId || selectedId);
      updateStats(cameraStatus);
      updateTopStatus(cameraStatus);
      updateCameraUi(cameraStatus);
      startCaptureLoop();
    } catch (err) {
      browserActive = false;
      stopCaptureLoop();
      if (mediaStream) {
        mediaStream.getTracks().forEach(function (track) { track.stop(); });
        mediaStream = null;
      }
      if (browserVideo) browserVideo.srcObject = null;
      browserWarning = err.message || 'Could not open the browser camera.';
      showWarning(browserWarning);
      throw err;
    } finally {
      cameraActionPending = false;
      if (cameraToggle) cameraToggle.disabled = false;
      updateCameraUi(cameraStatus);
    }
  }

  function startCaptureLoop() {
    stopCaptureLoop();
    const interval = Math.max(250, Number(config.frameIntervalMs) || 700);
    captureTimer = setInterval(captureAndSend, interval);
    setTimeout(captureAndSend, 250);
  }

  function stopCaptureLoop() {
    if (captureTimer) {
      clearInterval(captureTimer);
      captureTimer = null;
    }
  }

  async function captureAndSend() {
    if (!browserActive || frameInFlight || !browserVideo) return;
    if (browserVideo.readyState < 2 || !browserVideo.videoWidth || !browserVideo.videoHeight) return;
    if (!config.browserFrameUrl) return;

    frameInFlight = true;
    try {
      const width = browserVideo.videoWidth;
      const height = browserVideo.videoHeight;
      captureCanvas.width = width;
      captureCanvas.height = height;
      const context = captureCanvas.getContext('2d', { alpha: false });
      context.drawImage(browserVideo, 0, 0, width, height);

      const blob = await new Promise(function (resolve) {
        captureCanvas.toBlob(resolve, 'image/jpeg', 0.82);
      });
      if (!blob) return;

      const response = await fetchWithTimeout(config.browserFrameUrl, {
        method: 'POST',
        cache: 'no-store',
        headers: {
          'Content-Type': 'image/jpeg',
          'X-CSRF-Token': config.csrfToken || ''
        },
        body: blob
      }, 15000);
      const result = await response.json().catch(function () { return {}; });

      if (response.status === 409) {
        await stopBrowserCamera(true);
        browserWarning = result.error || 'The browser camera session expired. Click Open Camera again.';
        showWarning(browserWarning);
        refreshStatus();
        return;
      }
      if (!response.ok || result.ok === false) {
        throw new Error(result.error || 'Camera frame was not accepted.');
      }

      browserWarning = '';
      showWarning('');
      cameraStatus = result.status || cameraStatus;
      updateStats(cameraStatus);
      updateTopStatus(cameraStatus);
      drawBoxes(result.boxes || []);
      announceRecorded(result.boxes || []);
      updateCameraUi(cameraStatus);
    } catch (err) {
      browserWarning = err.message || 'Camera upload failed. Retrying...';
      showWarning(browserWarning);
    } finally {
      frameInFlight = false;
    }
  }

  async function stopBrowserCamera(skipServer) {
    const wasActive = browserActive;
    browserActive = false;
    stopCaptureLoop();
    clearOverlay();

    if (mediaStream) {
      mediaStream.getTracks().forEach(function (track) { track.stop(); });
      mediaStream = null;
    }
    if (browserVideo) browserVideo.srcObject = null;
    browserWarning = '';

    if (wasActive && !skipServer && config.browserStopUrl) {
      try {
        await fetch(config.browserStopUrl, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': config.csrfToken || ''
          },
          body: '{}',
          keepalive: true
        });
      } catch (err) { /* the session will expire on the server */ }
    }

    cameraStatus = {
      camera: 'stopped',
      mode: 'browser',
      running: false,
      message: 'Browser camera is closed.'
    };
    updateTopStatus(cameraStatus);
    updateCameraUi(cameraStatus);
    refreshStatus();
  }

  function drawBoxes(boxes) {
    if (!browserOverlay || !browserVideo) return;
    const width = browserVideo.videoWidth || browserOverlay.width;
    const height = browserVideo.videoHeight || browserOverlay.height;
    if (browserOverlay.width !== width) browserOverlay.width = width;
    if (browserOverlay.height !== height) browserOverlay.height = height;

    const context = browserOverlay.getContext('2d');
    context.clearRect(0, 0, width, height);
    if (!boxes.length) return;

    context.lineWidth = Math.max(2, Math.round(width / 320));
    context.font = Math.max(14, Math.round(width / 45)) + 'px sans-serif';
    context.textBaseline = 'top';

    boxes.forEach(function (box) {
      const color = box.known ? '#22c55e' : '#ef4444';
      context.strokeStyle = color;
      context.strokeRect(box.left, box.top, box.right - box.left, box.bottom - box.top);

      const label = box.recorded
        ? (box.label || 'SAFE') + ' - RECORDED'
        : (box.label || (box.known ? 'MATCH' : 'UNKNOWN'));
      const padding = 6;
      const textWidth = context.measureText(label).width;
      const textHeight = parseInt(context.font, 10) + padding;
      const labelTop = Math.max(0, box.top - textHeight);

      context.fillStyle = color;
      context.fillRect(box.left, labelTop, textWidth + padding * 2, textHeight);
      context.fillStyle = '#ffffff';
      context.fillText(label, box.left + padding, labelTop + padding / 2);
    });
  }

  function clearOverlay() {
    if (!browserOverlay) return;
    const context = browserOverlay.getContext('2d');
    context.clearRect(0, 0, browserOverlay.width, browserOverlay.height);
  }

  function announceRecorded(boxes) {
    const recorded = boxes.filter(function (box) { return box.recorded; });
    if (!recorded.length) return;
    const latest = recorded[recorded.length - 1];
    announce({ fullname: latest.fullname });
  }

  async function toggleCamera() {
    if (cameraActionPending) return;
    if (cameraMode() === 'browser') {
      try {
        if (browserActive) {
          await stopBrowserCamera(false);
        } else {
          await startBrowserCamera();
        }
      } catch (err) {
        announce({}, '✗ ' + (err.message || 'Camera request failed'), true);
      }
      return;
    }
    await toggleServerCamera();
  }

  async function onSourceChange() {
    if (cameraActionPending) return;
    if (cameraMode() === 'server') {
      if (browserActive) await stopBrowserCamera(false);
      hideBrowserVideo();
    } else {
      hideServerStream();
    }
    updateCameraUi(cameraStatus);
    refreshStatus();
  }

  async function onDeviceChange() {
    if (cameraMode() !== 'browser' || !browserActive || cameraActionPending) return;
    try {
      await stopBrowserCamera(false);
      await startBrowserCamera();
    } catch (err) {
      announce({}, '✗ ' + (err.message || 'Could not switch camera'), true);
    }
  }

  // ---------------------------------------------------------- status
  async function refreshStatus() {
    try {
      const separator = config.statusUrl.indexOf('?') === -1 ? '?' : '&';
      const url = config.statusUrl + separator + 'source=' + encodeURIComponent(cameraMode());
      const response = await fetch(url, { cache: 'no-store' });
      const status = await response.json();

      updateStats(status);
      updateTopStatus(status);
      updateCameraUi(status);
    } catch (err) {
      if (camDot) camDot.style.background = 'var(--danger)';
      if (camState) camState.textContent = 'server unreachable';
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
  if (cameraSource) {
    cameraSource.addEventListener('change', onSourceChange);
  }
  if (cameraDevice) {
    cameraDevice.addEventListener('change', onDeviceChange);
  }

  window.addEventListener('pagehide', function () {
    stopCaptureLoop();
    if (mediaStream) {
      mediaStream.getTracks().forEach(function (track) { track.stop(); });
      mediaStream = null;
    }
    if (browserActive && config.browserStopUrl) {
      try {
        fetch(config.browserStopUrl, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': config.csrfToken || ''
          },
          body: '{}',
          keepalive: true
        });
      } catch (err) { /* session will expire */ }
    }
  });

  updateCameraUi(cameraStatus);
  refreshDeviceList();
  refreshStatus();
  refreshEvents();
  setInterval(refreshStatus, 2000);
  setInterval(refreshEvents, 2000);
})();
