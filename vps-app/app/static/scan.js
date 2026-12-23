// Shelf scanner: a preview of the photo, and the phone camera inside the Android app.
(function () {
  const input = document.getElementById('imageInput');
  const preview = document.getElementById('preview');
  const submit = document.getElementById('scanSubmit');
  const form = document.getElementById('scanForm');
  const busy = document.getElementById('scanBusy');
  let nativeBlob = null;

  function showPreview(src) { preview.src = src; preview.classList.remove('hidden'); submit.disabled = false; }

  input.addEventListener('change', () => {
    if (input.files && input.files[0]) { nativeBlob = null; showPreview(URL.createObjectURL(input.files[0])); }
  });

  // Native Capacitor camera inside the Android APK (@capacitor/camera); web file input fallback otherwise
  const Cap = window.Capacitor;
  const Camera = Cap && Cap.isNativePlatform && Cap.isNativePlatform() && Cap.Plugins && Cap.Plugins.Camera;
  if (Camera) {
    const btn = document.getElementById('nativeCameraBtn');
    btn.classList.remove('hidden');
    btn.addEventListener('click', async () => {
      try {
        const photo = await Camera.getPhoto({ quality: 80, resultType: 'base64', source: 'CAMERA', width: 1600, correctOrientation: true });
        const bytes = Uint8Array.from(atob(photo.base64String), c => c.charCodeAt(0));
        nativeBlob = new Blob([bytes], { type: 'image/' + (photo.format === 'png' ? 'png' : 'jpeg') });
        showPreview('data:' + nativeBlob.type + ';base64,' + photo.base64String);
      } catch (e) { console.warn('Camera cancelled', e); }
    });
  }

  form.addEventListener('submit', async (ev) => {
    if (!nativeBlob) { busy.classList.remove('hidden'); submit.disabled = true; return; }  // normal multipart POST
    ev.preventDefault();
    busy.classList.remove('hidden'); submit.disabled = true;
    const fd = new FormData();
    fd.append('image', nativeBlob, 'scan.' + (nativeBlob.type === 'image/png' ? 'png' : 'jpg'));
    try {
      const resp = await fetch('/api/scan', { method: 'POST', body: fd, headers: { 'Accept': 'application/json' }, credentials: 'same-origin' });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.report_url) { window.location.href = data.report_url; return; }
      window.location.href = '/scan?error=' + encodeURIComponent(data.detail || 'Scan failed, please try again.');
    } catch (e) { window.location.href = '/scan?error=' + encodeURIComponent('Network error during scan.'); }
  });
})();
