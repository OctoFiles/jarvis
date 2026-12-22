package de.jarvis.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.Bitmap;
import android.graphics.PixelFormat;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.Image;
import android.media.ImageReader;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Base64;
import android.util.DisplayMetrics;
import android.view.WindowManager;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;

/**
 * Haelt einen laufenden Jarvis-Anruf (Mikrofon) und optional die
 * Bildschirmfreigabe des Handys als Foreground-Service am Leben.
 *
 * Android 14 verlangt fuer MediaProjection einen Foreground-Service mit
 * foregroundServiceType "mediaProjection" und dass startForeground VOR
 * getMediaProjection aufgerufen wird. Darum laufen Anruf und Freigabe in
 * diesem einen Service.
 */
public class CallForegroundService extends Service {

    public static final String ACTION_START_CALL = "de.jarvis.app.action.START_CALL";
    public static final String ACTION_STOP_CALL = "de.jarvis.app.action.STOP_CALL";
    public static final String ACTION_START_SCREEN = "de.jarvis.app.action.START_SCREEN";
    public static final String ACTION_STOP_SCREEN = "de.jarvis.app.action.STOP_SCREEN";
    public static final String EXTRA_RESULT_CODE = "result_code";
    public static final String EXTRA_RESULT_DATA = "result_data";

    private static final String CHANNEL_ID = "jarvis_call";
    private static final int NOTIF_ID = 4715;
    // Stream-Konfiguration (FPS/Breite/Qualitaet) - per setScreenShareConfig
    // aus der Web-Oberflaeche setzbar; Defaults = phone_screen_* Einstellungen.
    private static final int DEFAULT_FPS = 5;
    private static final int DEFAULT_WIDTH = 720;
    private static final int DEFAULT_QUALITY = 60;
    private static volatile int cfgFps = DEFAULT_FPS;
    private static volatile int cfgWidth = DEFAULT_WIDTH;
    private static volatile int cfgQuality = DEFAULT_QUALITY;
    private static volatile CallForegroundService sInstance;
    private Handler mainHandler;

    private volatile boolean callActive = false;
    private volatile boolean screenActive = false;
    private boolean foregroundStarted = false;

    private MediaProjection mediaProjection;
    private MediaProjection.Callback projectionCallback;
    private VirtualDisplay virtualDisplay;
    private ImageReader imageReader;
    private HandlerThread captureThread;
    private Handler captureHandler;
    private volatile String lastFrameB64;
    private volatile long lastSentAt = 0L;
    private long lastProcessedAt = 0L;

    private final Runnable resendTask = new Runnable() {
        public void run() {
            try {
                if (!screenActive) {
                    return;
                }
                long now = SystemClock.elapsedRealtime();
                String frame = lastFrameB64;
                if (frame != null && now - lastSentAt >= frameIntervalMs() - sendLeadMs()) {
                    lastSentAt = now;
                    MainActivity.deliverPhoneScreenFrame(frame);
                }
            } catch (Exception ignored) {
            }
            Handler h = captureHandler;
            if (screenActive && h != null) {
                h.postDelayed(this, frameIntervalMs());
            }
        }
    };

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        sInstance = this;
        mainHandler = new Handler(Looper.getMainLooper());
        createNotificationChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? "" : String.valueOf(intent.getAction());
        try {
            if (ACTION_START_CALL.equals(action)) {
                callActive = true;
                ensureForeground();
            } else if (ACTION_STOP_CALL.equals(action)) {
                callActive = false;
                if (screenActive) {
                    ensureForeground();
                } else {
                    stopServiceNow();
                }
            } else if (ACTION_START_SCREEN.equals(action)) {
                startScreenShare(intent);
            } else if (ACTION_STOP_SCREEN.equals(action)) {
                stopScreenShare(true);
            } else if (!callActive && !screenActive) {
                stopServiceNow();
            } else {
                ensureForeground();
            }
        } catch (Exception exc) {
            try {
                MainActivity.notifyScreenShareState(false, "Dienstfehler: " + safeMessage(exc));
            } catch (Exception ignored) {
            }
            if (!callActive && !screenActive) {
                stopServiceNow();
            }
        }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        screenActive = false;
        releaseScreenResources();
        if (sInstance == this) {
            sInstance = null;
        }
        super.onDestroy();
    }

    // ------------------------------------------------------------------
    // Benachrichtigung / Foreground
    // ------------------------------------------------------------------
    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            try {
                NotificationManager nm = (NotificationManager) getSystemService(
                        Context.NOTIFICATION_SERVICE);
                if (nm != null) {
                    NotificationChannel channel = new NotificationChannel(
                            CHANNEL_ID, "Jarvis-Anruf", NotificationManager.IMPORTANCE_LOW);
                    channel.setDescription("Laufender Anruf und Bildschirmfreigabe");
                    nm.createNotificationChannel(channel);
                }
            } catch (Exception ignored) {
            }
        }
    }

    private Notification buildNotification() {
        String text;
        if (callActive && screenActive) {
            text = "Anruf laeuft - Bildschirm wird geteilt";
        } else if (callActive) {
            text = "Anruf mit Jarvis laeuft";
        } else {
            text = "Bildschirm wird mit Jarvis geteilt";
        }
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int piFlags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) {
            piFlags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pi = PendingIntent.getActivity(this, 0, open, piFlags);
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }
        builder.setSmallIcon(android.R.drawable.ic_menu_call)
                .setContentTitle("Jarvis-Anruf")
                .setContentText(text)
                .setOngoing(true)
                .setCategory(Notification.CATEGORY_CALL)
                .setContentIntent(pi);
        try {
            builder.setVisibility(Notification.VISIBILITY_PUBLIC);
        } catch (Exception ignored) {
        }
        if (Build.VERSION.SDK_INT >= 16) {
            builder.setPriority(Notification.PRIORITY_LOW);
        }
        return builder.build();
    }

    private void ensureForeground() {
        if (!callActive && !screenActive) {
            stopServiceNow();
            return;
        }
        Notification notification = buildNotification();
        boolean started = false;
        if (Build.VERSION.SDK_INT >= 29) {
            int types = 0;
            if (callActive) {
                types |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
            }
            if (screenActive) {
                types |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION;
            }
            if (types != 0) {
                try {
                    startForeground(NOTIF_ID, notification, types);
                    started = true;
                } catch (Exception ignored) {
                    started = false;
                }
            }
        }
        if (!started) {
            try {
                startForeground(NOTIF_ID, notification);
                started = true;
            } catch (Exception ignored) {
            }
        }
        foregroundStarted = started;
        try {
            NotificationManager nm = (NotificationManager) getSystemService(
                    Context.NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.notify(NOTIF_ID, notification);
            }
        } catch (Exception ignored) {
        }
    }

    private void stopServiceNow() {
        try {
            if (Build.VERSION.SDK_INT >= 24) {
                stopForeground(STOP_FOREGROUND_REMOVE);
            } else {
                stopForeground(true);
            }
        } catch (Exception ignored) {
        }
        foregroundStarted = false;
        try {
            stopSelf();
        } catch (Exception ignored) {
        }
    }

    // ------------------------------------------------------------------
    // Bildschirmfreigabe
    // ------------------------------------------------------------------
    private void startScreenShare(Intent intent) {
        // Android erlaubt pro Freigabe nur EINEN virtuellen Bildschirm und
        // nur EINEN getMediaProjection-Aufruf mit den Ergebnis-Daten. Ein
        // zweiter Start waehrend einer laufenden Freigabe wird verworfen.
        if (screenActive && mediaProjection != null) {
            return;
        }
        releaseScreenResources();
        loadStreamConfigFromPrefs();
        screenActive = false;
        lastFrameB64 = null;
        lastSentAt = 0L;
        lastProcessedAt = 0L;

        int resultCode = 0;
        Intent data = null;
        try {
            resultCode = intent == null ? 0 : intent.getIntExtra(EXTRA_RESULT_CODE, 0);
            if (intent != null) {
                data = intent.getParcelableExtra(EXTRA_RESULT_DATA);
            }
        } catch (Exception ignored) {
        }
        if (data == null) {
            MainActivity.notifyScreenShareState(false, "Bildschirmfreigabe wurde abgebrochen.");
            if (callActive) {
                ensureForeground();
            } else {
                stopServiceNow();
            }
            return;
        }

        screenActive = true;
        try {
            // ZUERST Foreground mit passendem Typ (Android 14 Pflicht).
            ensureForeground();
            if (!foregroundStarted) {
                throw new IllegalStateException("Foreground-Service konnte nicht gestartet werden.");
            }
            MediaProjectionManager manager = (MediaProjectionManager) getSystemService(
                    Context.MEDIA_PROJECTION_SERVICE);
            if (manager == null) {
                throw new IllegalStateException("MediaProjection nicht verfuegbar.");
            }
            final MediaProjection projection = manager.getMediaProjection(resultCode, data);
            if (projection == null) {
                throw new IllegalStateException("Bildschirmfreigabe wurde nicht erlaubt.");
            }
            mediaProjection = projection;
            projectionCallback = new MediaProjection.Callback() {
                @Override
                public void onStop() {
                    handleProjectionStopped();
                }
            };
            // Callback MUSS vor createVirtualDisplay registriert sein.
            projection.registerCallback(projectionCallback, new Handler(Looper.getMainLooper()));

            startCapture(projection);
            MainActivity.notifyScreenShareState(true, "");
        } catch (Exception exc) {
            screenActive = false;
            releaseScreenResources();
            MainActivity.notifyScreenShareState(false,
                    "Bildschirmfreigabe fehlgeschlagen: " + safeMessage(exc));
            if (callActive) {
                ensureForeground();
            } else {
                stopServiceNow();
            }
        }
    }

    private void startCapture(MediaProjection projection) {
        DisplayMetrics metrics = new DisplayMetrics();
        int srcW = 0;
        int srcH = 0;
        int srcDpi = 0;
        try {
            WindowManager wm = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
            if (wm != null && wm.getDefaultDisplay() != null) {
                wm.getDefaultDisplay().getRealMetrics(metrics);
                srcW = metrics.widthPixels;
                srcH = metrics.heightPixels;
                srcDpi = metrics.densityDpi;
            }
        } catch (Exception ignored) {
        }
        if (srcW <= 0 || srcH <= 0) {
            DisplayMetrics fallback = getResources().getDisplayMetrics();
            srcW = fallback.widthPixels;
            srcH = fallback.heightPixels;
            srcDpi = fallback.densityDpi;
        }
        if (srcW <= 0 || srcH <= 0) {
            srcW = 540;
            srcH = 960;
        }
        if (srcDpi <= 0) {
            srcDpi = 240;
        }
        int targetW = Math.min(srcW, clampWidth(cfgWidth));
        if (targetW < 1) {
            targetW = 1;
        }
        int targetH = Math.max(1, Math.round(srcH * (targetW / (float) srcW)));
        int targetDpi = Math.max(1, Math.round(srcDpi * (targetW / (float) srcW)));
        final int frameW = targetW;
        final int frameH = targetH;

        captureThread = new HandlerThread("jarvis-screen-capture");
        captureThread.start();
        captureHandler = new Handler(captureThread.getLooper());

        imageReader = ImageReader.newInstance(frameW, frameH, PixelFormat.RGBA_8888, 2);
        imageReader.setOnImageAvailableListener(new ImageReader.OnImageAvailableListener() {
            public void onImageAvailable(ImageReader reader) {
                Image image = null;
                try {
                    image = reader.acquireLatestImage();
                    if (image == null || !screenActive) {
                        return;
                    }
                    long now = SystemClock.elapsedRealtime();
                    if (now - lastProcessedAt < frameIntervalMs() - sendLeadMs()) {
                        return;
                    }
                    lastProcessedAt = now;
                    Image.Plane plane = image.getPlanes()[0];
                    ByteBuffer buffer = plane.getBuffer();
                    int pixelStride = plane.getPixelStride();
                    int rowStride = plane.getRowStride();
                    int rowPadding = rowStride - pixelStride * frameW;
                    if (rowPadding < 0) {
                        rowPadding = 0;
                    }
                    int paddedW = frameW + rowPadding / pixelStride;
                    if (paddedW < frameW) {
                        paddedW = frameW;
                    }
                    buffer.rewind();
                    Bitmap raw = Bitmap.createBitmap(paddedW, frameH, Bitmap.Config.ARGB_8888);
                    raw.copyPixelsFromBuffer(buffer);
                    Bitmap cropped = raw;
                    if (raw.getWidth() != frameW) {
                        cropped = Bitmap.createBitmap(raw, 0, 0, frameW, frameH);
                    }
                    ByteArrayOutputStream out = new ByteArrayOutputStream(65536);
                    boolean ok = cropped.compress(Bitmap.CompressFormat.JPEG, clampQuality(cfgQuality), out);
                    if (cropped != raw) {
                        try {
                            cropped.recycle();
                        } catch (Exception ignored) {
                        }
                    }
                    try {
                        raw.recycle();
                    } catch (Exception ignored) {
                    }
                    if (ok) {
                        String b64 = Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP);
                        lastFrameB64 = b64;
                        long sent = SystemClock.elapsedRealtime();
                        if (sent - lastSentAt >= frameIntervalMs() - sendLeadMs()) {
                            lastSentAt = sent;
                            MainActivity.deliverPhoneScreenFrame(b64);
                        }
                    }
                } catch (Exception ignored) {
                } finally {
                    if (image != null) {
                        try {
                            image.close();
                        } catch (Exception ignored) {
                        }
                    }
                }
            }
        }, captureHandler);

        virtualDisplay = projection.createVirtualDisplay(
                "JarvisScreen",
                frameW, frameH, targetDpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                imageReader.getSurface(), null, captureHandler);
        if (virtualDisplay == null) {
            throw new IllegalStateException("Virtueller Bildschirm konnte nicht erstellt werden.");
        }
        captureHandler.postDelayed(resendTask, frameIntervalMs());
    }

    private void handleProjectionStopped() {
        if (!screenActive) {
            return;
        }
        screenActive = false;
        releaseScreenResources();
        MainActivity.notifyScreenShareState(false, "Bildschirmfreigabe wurde beendet.");
        if (callActive) {
            ensureForeground();
        } else {
            stopServiceNow();
        }
    }

    private void stopScreenShare(boolean notifyWeb) {
        boolean wasActive = screenActive;
        screenActive = false;
        releaseScreenResources();
        if (notifyWeb && wasActive) {
            MainActivity.notifyScreenShareState(false, "");
        } else if (notifyWeb && !wasActive) {
            MainActivity.notifyScreenShareState(false, "");
        }
        if (callActive) {
            ensureForeground();
        } else {
            stopServiceNow();
        }
    }

    /** Gibt nur die Aufnahme-Ressourcen frei; die Projektion bleibt aktiv. */
    private void releaseCaptureResources() {
        Handler h = captureHandler;
        if (h != null) {
            try {
                h.removeCallbacks(resendTask);
            } catch (Exception ignored) {
            }
        }
        if (virtualDisplay != null) {
            try {
                virtualDisplay.release();
            } catch (Exception ignored) {
            }
            virtualDisplay = null;
        }
        if (imageReader != null) {
            try {
                imageReader.setOnImageAvailableListener(null, null);
            } catch (Exception ignored) {
            }
            try {
                imageReader.close();
            } catch (Exception ignored) {
            }
            imageReader = null;
        }
        captureHandler = null;
        if (captureThread != null) {
            try {
                captureThread.quitSafely();
            } catch (Exception ignored) {
            }
            captureThread = null;
        }
        lastFrameB64 = null;
    }

    private void releaseScreenResources() {
        releaseCaptureResources();
        MediaProjection projection = mediaProjection;
        MediaProjection.Callback callback = projectionCallback;
        mediaProjection = null;
        projectionCallback = null;
        if (projection != null) {
            if (callback != null) {
                try {
                    projection.unregisterCallback(callback);
                } catch (Exception ignored) {
                }
            }
            try {
                projection.stop();
            } catch (Exception ignored) {
            }
        }
        lastFrameB64 = null;
    }

    /** Neue Stream-Konfiguration von der Web-Oberflaeche (MainActivity-Bridge). */
    public static void applyStreamConfig(int fps, int width, int quality) {
        cfgFps = clampFps(fps);
        cfgWidth = clampWidth(width);
        cfgQuality = clampQuality(quality);
        CallForegroundService svc = sInstance;
        if (svc != null) {
            svc.restartCaptureForConfig();
        }
    }

    /**
     * Uebernimmt neue Stream-Einstellungen waehrend der Freigabe.
     *
     * FPS und JPEG-Qualitaet werden live aus cfgFps/cfgQuality gelesen. Der
     * virtuelle Bildschirm bleibt bestehen: Android 14/15 verbietet einen
     * zweiten createVirtualDisplay-Aufruf auf derselben MediaProjection
     * ("Don't take multiple captures ... on the same instance"). Deshalb wird
     * hier nur der Aufnahme-Takt neu gesetzt. Eine neue Breite greift beim
     * naechsten Start der Freigabe (loadStreamConfigFromPrefs).
     */
    private void restartCaptureForConfig() {
        Handler h = mainHandler;
        if (h == null) {
            return;
        }
        h.post(new Runnable() {
            public void run() {
                Handler c = captureHandler;
                if (!screenActive || c == null) {
                    return;
                }
                try {
                    c.removeCallbacks(resendTask);
                } catch (Exception ignored) {
                }
                lastProcessedAt = 0L;
                c.postDelayed(resendTask, frameIntervalMs());
            }
        });
    }

    private void loadStreamConfigFromPrefs() {
        try {
            android.content.SharedPreferences prefs =
                    getSharedPreferences("jarvis_stream", MODE_PRIVATE);
            if (prefs.contains("fps")) {
                cfgFps = clampFps(prefs.getInt("fps", cfgFps));
            }
            if (prefs.contains("width")) {
                cfgWidth = clampWidth(prefs.getInt("width", cfgWidth));
            }
            if (prefs.contains("quality")) {
                cfgQuality = clampQuality(prefs.getInt("quality", cfgQuality));
            }
        } catch (Exception ignored) {
        }
    }

    private static int clampFps(int v) {
        return Math.max(1, Math.min(30, v));
    }

    private static int clampWidth(int v) {
        return Math.max(320, Math.min(1920, v));
    }

    private static int clampQuality(int v) {
        return Math.max(20, Math.min(95, v));
    }

    private static long frameIntervalMs() {
        return Math.max(33L, 1000L / clampFps(cfgFps));
    }

    private static long sendLeadMs() {
        return Math.min(100L, frameIntervalMs() / 4L);
    }

    private static String safeMessage(Exception exc) {
        String text = exc == null ? "" : String.valueOf(exc.getMessage());
        if (text == null || text.trim().isEmpty()) {
            text = exc == null ? "Unbekannter Fehler" : exc.getClass().getSimpleName();
        }
        return text;
    }
}
