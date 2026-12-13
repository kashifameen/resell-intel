import type { CapacitorConfig } from '@capacitor/cli';

const appDomain = process.env.APP_DOMAIN || 'deals.kashjelly.vip';
const serverUrl = `https://${appDomain.replace(/^https?:\/\//, '').replace(/\/$/, '')}`;

const config: CapacitorConfig = {
  appId: 'com.resellintel.app',
  appName: 'Resell Intel UK',
  webDir: 'www',
  server: {
    url: serverUrl,
    cleartext: false,
    androidScheme: 'https',
  },
  android: {
    backgroundColor: '#070b14',
    allowMixedContent: false,
  },
  plugins: {
    SplashScreen: {
      launchShowDuration: 1200,
      backgroundColor: '#070b14',
      showSpinner: false,
      androidScaleType: 'CENTER_CROP',
    },
    StatusBar: {
      backgroundColor: '#070b14',
      style: 'DARK',
      overlaysWebView: false,
    },
    Camera: {
      // Shelf Scanner on /scan uses Camera.getPhoto({ source: 'CAMERA' }) via the native bridge
    },
    PushNotifications: {
      presentationOptions: ['badge', 'sound', 'alert'],
    },
  },
};

export default config;
