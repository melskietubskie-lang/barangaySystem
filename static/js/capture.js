/* ------------------------------------------------------------------
   Photo capture for resident enrolment.
   Uses the browser camera (getUserMedia) or a multi-file upload, sends
   each shot to the server which turns it into a face vector.

   A resident needs MIN_SAMPLES (3) usable photos and may have at most
   MAX_SAMPLES (10).  Files are uploaded one at a time because every
   photo costs about a second of server-side face encoding.
------------------------------------------------------------------ */

(function () {
  const config = window.ENROLL_CONFIG || {};
  const MIN_SAMPLES = config.minSamples || 3;
  const MAX_SAMPLES = config.maxSamples || 10;

  const video = document.getElementById('video');
  const canvas = document.getElementById('canvas');
  const placeholder = document.getElementById('placeholder');
  const startBtn = document.getElementById('start-btn');
  const captureBtn = document.getElementById('capture-btn');
  const fileInput = document.getElementById('file-input');
  const grid = document.getElementById('shot-grid');
  const counter = document.getElementById('photo-counter');
  const status = document.getElementById('enroll-status');
  const finishBtn = document.querySelector('#finish-form button');

  let stream = null;
  let stored = Number(config.stored) || 0;
  let uploading = false;

  function updateUi() {
    counter.textContent = stored + ' / ' + MAX_SAMPLES + ' photos';
    counter.className = 'badge ' + (stored >= MIN_SAMPLES ? 'safe' : 'neutral');

    if (finishBtn) {
      const enough = stored >= MIN_SAMPLES;
      finishBtn.disabled = !enough;
      finishBtn.title = enough ? '' : 'Add at least ' + MIN_SAMPLES + ' photos first.';
    }

    if (stored >= MAX_SAMPLES) {
      captureBtn.disabled = true;
    } else if (stream) {
      captureBtn.disabled = false;
    }
  }

  function setStatus(message, kind) {
    if (!status) return;
    status.textContent = message;
    status.className = kind === 'error' ? 'alert-box' : 'muted';
  }

  function startCamera() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus('This browser does not support camera access. Use "Upload Photos" instead.', 'error');
      return;
    }

    navigator.mediaDevices.getUserMedia({
      video: { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: 'user' },
      audio: false
    }).then(function (mediaStream) {
      stream = mediaStream;
      video.srcObject = mediaStream;
      video.style.display = 'block';
      placeholder.style.display = 'none';
      captureBtn.disabled = stored >= MAX_SAMPLES;
      startBtn.textContent = '● Stop Camera';
      setStatus('Camera is ready. Capture ' + MIN_SAMPLES + ' to ' + MAX_SAMPLES + ' photos.');
    }).catch(function (error) {
      setStatus('Camera could not be started (' + error.name + '). Use "Upload Photos" instead.', 'error');
    });
  }

  function stopCamera() {
    if (stream) {
      stream.getTracks().forEach(function (track) { track.stop(); });
      stream = null;
    }
    video.style.display = 'none';
    placeholder.style.display = 'block';
    captureBtn.disabled = true;
    startBtn.textContent = '▶ Start Camera';
  }

  function addThumbnail(url, ok) {
    const item = document.createElement('div');
    item.className = 'shot';

    const img = document.createElement('img');
    img.src = url;
    item.appendChild(img);

    const badge = document.createElement('span');
    badge.className = 'badge ' + (ok ? 'safe' : 'missing');
    badge.textContent = ok ? 'OK' : 'NO FACE';
    item.appendChild(badge);

    grid.prepend(item);
  }

  function sendBlob(blob, previewUrl) {
    const data = new FormData();
    data.append('photo', blob, 'photo.jpg');

    return fetch(config.uploadUrl, {
      method: 'POST',
      headers: { 'X-CSRF-Token': config.csrfToken || '' },
      body: data
    })
      .then(function (response) {
        return response.json().then(function (body) {
          return { status: response.status, body: body };
        });
      })
      .then(function (result) {
        const body = result.body || {};

        if (body.ok) {
          stored = body.total;
          updateUi();
          addThumbnail(previewUrl, body.stored > 0);

          if (body.stored === 0) {
            setStatus('No face was detected in that photo - please retake it. ' +
                      stored + ' of ' + MAX_SAMPLES + ' stored.', 'error');
          } else if (stored < MIN_SAMPLES) {
            setStatus(body.message + ' ' + stored + ' of ' + MAX_SAMPLES +
                      ' stored - at least ' + MIN_SAMPLES + ' are needed.', 'error');
          } else {
            setStatus(body.message + ' ' + stored + ' of ' + MAX_SAMPLES + ' stored.');
          }
        } else {
          addThumbnail(previewUrl, false);
          setStatus(body.error || 'Upload failed.', 'error');
        }
      })
      .catch(function () {
        addThumbnail(previewUrl, false);
        setStatus('Upload failed - check the server connection.', 'error');
      });
  }

  function capture() {
    if (!stream || stored >= MAX_SAMPLES) return;

    const width = video.videoWidth || 640;
    const height = video.videoHeight || 480;
    canvas.width = width;
    canvas.height = height;

    const context = canvas.getContext('2d');
    context.drawImage(video, 0, 0, width, height);

    canvas.toBlob(function (blob) {
      if (!blob) {
        setStatus('Could not read the frame from the camera.', 'error');
        return;
      }
      sendBlob(blob, canvas.toDataURL('image/jpeg', 0.7));
    }, 'image/jpeg', 0.9);
  }

  function uploadFile(file) {
    if (!file) return Promise.resolve();

    // read first so the queue below stays strictly sequential
    return new Promise(function (resolve) {
      const reader = new FileReader();
      reader.onload = function (event) { resolve(event.target.result); };
      reader.onerror = function () { resolve(null); };
      reader.readAsDataURL(file);
    }).then(function (previewUrl) {
      if (previewUrl === null) {
        setStatus('Could not read "' + file.name + '".', 'error');
        return null;
      }
      return sendBlob(file, previewUrl);
    });
  }

  function uploadBatch(files) {
    if (!files.length) return Promise.resolve();
    if (uploading) {
      setStatus('Still uploading the previous photos - please wait.', 'error');
      return Promise.resolve();
    }
    uploading = true;

    const room = Math.max(0, MAX_SAMPLES - stored);
    if (room === 0) {
      uploading = false;
      setStatus('Maximum of ' + MAX_SAMPLES + ' photos already stored for this resident.', 'error');
      return Promise.resolve();
    }

    const batch = files.slice(0, room);
    if (files.length > room) {
      setStatus('Only ' + room + ' more photo(s) can be added (maximum ' +
                MAX_SAMPLES + '). Skipping ' + (files.length - room) + '.', 'error');
    }

    // upload one photo at a time: each one takes ~1 s to encode on the server
    return batch.reduce(function (chain, file) {
      return chain.then(function () {
        if (stored >= MAX_SAMPLES) return null;
        return uploadFile(file);
      });
    }, Promise.resolve()).then(function () {
      uploading = false;
      if (stored >= MAX_SAMPLES) {
        setStatus(MAX_SAMPLES + ' of ' + MAX_SAMPLES +
                  ' photos stored - the maximum. Press "Finish Enrolment".');
      } else if (stored >= MIN_SAMPLES) {
        setStatus(stored + ' of ' + MAX_SAMPLES + ' photos stored. You can add more ' +
                  'or press "Finish Enrolment".');
      }
    });
  }

  startBtn.addEventListener('click', function () {
    if (stream) { stopCamera(); } else { startCamera(); }
  });

  captureBtn.addEventListener('click', capture);

  fileInput.addEventListener('change', function () {
    const files = Array.prototype.slice.call(fileInput.files || []);
    fileInput.value = '';
    if (files.length) uploadBatch(files);
  });

  window.addEventListener('beforeunload', stopCamera);
  updateUi();
})();
