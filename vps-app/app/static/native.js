// The Android app (Capacitor) shows this site in a window of its own: its push alerts, its back button, its status bar.
(async function () {
  'use strict';
  const Cap = window.Capacitor;
  if (!Cap || !Cap.isNativePlatform || !Cap.isNativePlatform()) return;
  const Plugins = Cap.Plugins || {};

  if (Plugins.StatusBar) {
    Plugins.StatusBar.setBackgroundColor({ color: '#070b14' }).catch(() => {});
    Plugins.StatusBar.setStyle({ style: 'DARK' }).catch(() => {});
  }

  if (Plugins.App) {
    Plugins.App.addListener('backButton', ({ canGoBack }) => {
      if (window.closeBox && window.closeBox()) return;
      if (canGoBack && window.location.pathname !== '/') window.history.back();
      else Plugins.App.exitApp();
    });
  }

  const Push = Plugins.PushNotifications;
  if (!Push) return;

  // Android 8 and later: the channel the server sends to (channel_id "resell_deals_high")
  if (Push.createChannel) {
    try {
      await Push.createChannel({
        id: 'resell_deals_high', name: 'Deal Alerts (High Priority)', description: 'Instant UK arbitrage and category flip alerts',
        importance: 5, visibility: 1, sound: 'default', vibration: true, lights: true,
      });
    } catch (err) { console.warn('Channel creation skipped:', err); }
  }

  Push.addListener('registration', async (tokenObj) => {
    if (!tokenObj || !tokenObj.value) return;
    try {
      const resp = await fetch('/api/devices', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
        body: JSON.stringify({ token: tokenObj.value, platform: 'android' }),
      });
      const badge = document.getElementById('apkPushStatus');
      if (resp.ok && badge) badge.textContent = 'Connected & Registered on This Phone';
    } catch (err) { console.warn('FCM device registration deferred:', err); }
  });

  const reportOf = (data) => (data.report_id ? '/reports/' + encodeURIComponent(data.report_id) : '');

  // While the app is open: the alert on the page, with the shop and the purchase form one tap away
  Push.addListener('pushNotificationReceived', (notification) => {
    const data = notification.data || {}, actions = [];
    const cart = /^https:\/\//.test(data.cart_url || '');
    if (cart) actions.push({ label: 'Checkout ↗', href: data.cart_url, outside: true, go: true });
    if (/^https:\/\//.test(data.buy_url || '')) actions.push({ label: 'Buy ↗', href: data.buy_url, outside: true, go: !cart });
    if (data.voucher_code) actions.push({ label: 'Copy ' + data.voucher_code, copy: data.voucher_code });
    if (data.report_id) actions.push({ label: 'Log purchase', run: () => window.openInWindow('/log/' + encodeURIComponent(data.report_id), 'Log purchase') });
    else if (/^https:\/\//.test(data.report_url || '')) actions.push({ label: 'Open', href: data.report_url, outside: new URL(data.report_url).origin !== window.location.origin });
    if (reportOf(data)) actions.push({ label: 'Report', href: reportOf(data) });
    if (window.showToast) window.showToast(notification.title || 'New deal', actions, 12000, notification.body || '');
  });

  // A tap on the alert itself
  Push.addListener('pushNotificationActionPerformed', (action) => {
    const data = (action && action.notification && action.notification.data) || {};
    if (reportOf(data)) window.location.href = reportOf(data);
    else if (/^https:\/\//.test(data.report_url || '')) window.location.href = data.report_url;  // a watchlist hit opens its page under "Past alerts"
  });

  try {
    const perm = await Push.requestPermissions();
    if (perm && perm.receive === 'granted') await Push.register();
  } catch (err) { console.warn('Push permission error:', err); }
})();
