package de.jarvis.app;

import android.Manifest;
import android.annotation.TargetApi;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.media.AudioManager;
import android.media.projection.MediaProjectionManager;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.GeolocationPermissions;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Jarvis als echte Android-App: eine schlanke Huelle um die Web-Oberflaeche,
 * die das Backend auf dem PC ausliefert.
 *
 * Vorteil dieser Bauart: Die komplette Oberflaeche (Design, Funktionen, Fixes)
 * kommt live vom PC. Aendert sich Jarvis auf dem Rechner, ist die App beim
 * naechsten Oeffnen automatisch aktuell - ohne neues APK.
 */
public class MainActivity extends Activity {

    private static final String PREFS = "jarvis";
    private static final String KEY_URL = "server_url";
    private static final String KEY_TRUST = "trusted_ssl";
    private static final String DEFAULT_URL = "https://100.74.70.90:8537";
    private static final String LEGACY_DEFAULT_URL = "https://100.105.170.78:8537";
    private static final int PORT_HTTPS = 8537;
    private static final int PORT_HTTP = 8538;
    private static final int REQ_FILE = 4711;
    private static final int REQ_PERM = 4712;
    private static final int REQ_GEO = 4713;
    private static final int REQ_BRIDGE = 4714;
    private static final int REQ_SCREEN = 4715;

    private static MainActivity sInstance;
    private FrameLayout root;
    private WebView web;
    private ProgressBar bar;
    private TextView status;
    private ValueCallback<Uri[]> fileCallback;
    private PermissionRequest pendingPermission;
    private GeolocationPermissions.Callback pendingGeoCallback;
    private String pendingGeoOrigin;
    private boolean showingDialog = false;
    private AudioManager audioManager;
    private boolean callAudioActive = false;
    private boolean speakerphoneOn = true;
    private boolean screenShareActive = false;
    private boolean screenSharePending = false;
    private String lastBridgeRequest = "all";

    /** Kleine Bruecke fuer Standort-Berechtigung aus der Web-Oberflaeche. */
    public class AndroidBridge {
        @JavascriptInterface
        public boolean hasLocationPermission() {
            return granted(Manifest.permission.ACCESS_FINE_LOCATION)
                    || granted(Manifest.permission.ACCESS_COARSE_LOCATION);
        }

        @JavascriptInterface
        public boolean shouldShowLocationRationale() {
            if (Build.VERSION.SDK_INT < 23) return true;
            return shouldShowRequestPermissionRationale(Manifest.permission.ACCESS_FINE_LOCATION)
                    || shouldShowRequestPermissionRationale(Manifest.permission.ACCESS_COARSE_LOCATION);
        }

        @JavascriptInterface
        public void openAppSettings() {
            runOnUiThread(new Runnable() {
                public void run() {
                    try {
                        Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                Uri.parse("package:" + getPackageName()));
                        startActivity(intent);
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        @JavascriptInterface
        public boolean hasCameraPermission() {
            return granted(Manifest.permission.CAMERA);
        }

        @JavascriptInterface
        public boolean hasMicrophonePermission() {
            return granted(Manifest.permission.RECORD_AUDIO);
        }

        @JavascriptInterface
        public String getPermissionStatus() {
            return permissionStatusJson();
        }

        @JavascriptInterface
        public void requestLocationPermission() {
            lastBridgeRequest = "location";
            runOnUiThread(new Runnable() {
                public void run() {
                    if (hasLocationPermission()) {
                        Toast.makeText(MainActivity.this,
                                "Standort ist bereits erlaubt.", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    askPermissions(new String[]{
                            Manifest.permission.ACCESS_FINE_LOCATION,
                            Manifest.permission.ACCESS_COARSE_LOCATION}, REQ_BRIDGE,
                            "Standort");
                }
            });
        }

        @JavascriptInterface
        public void requestMediaPermissions() {
            lastBridgeRequest = "media";
            runOnUiThread(new Runnable() {
                public void run() {
                    List<String> need = new ArrayList<String>();
                    if (!granted(Manifest.permission.CAMERA)) need.add(Manifest.permission.CAMERA);
                    if (!granted(Manifest.permission.RECORD_AUDIO)) need.add(Manifest.permission.RECORD_AUDIO);
                    if (need.isEmpty()) {
                        Toast.makeText(MainActivity.this,
                                "Kamera und Mikrofon sind bereits erlaubt.", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    askPermissions(need.toArray(new String[need.size()]), REQ_BRIDGE,
                            "Kamera/Mikrofon");
                }
            });
        }

        @JavascriptInterface
        public void requestAllPermissions() {
            lastBridgeRequest = "all";
            runOnUiThread(new Runnable() {
                public void run() {
                    List<String> need = new ArrayList<String>();
                    if (!granted(Manifest.permission.ACCESS_FINE_LOCATION)) need.add(Manifest.permission.ACCESS_FINE_LOCATION);
                    if (!granted(Manifest.permission.ACCESS_COARSE_LOCATION)) need.add(Manifest.permission.ACCESS_COARSE_LOCATION);
                    if (!granted(Manifest.permission.CAMERA)) need.add(Manifest.permission.CAMERA);
                    if (!granted(Manifest.permission.RECORD_AUDIO)) need.add(Manifest.permission.RECORD_AUDIO);
                    if (Build.VERSION.SDK_INT >= 33
                            && !granted("android.permission.POST_NOTIFICATIONS")) {
                        need.add("android.permission.POST_NOTIFICATIONS");
                    }
                    if (need.isEmpty()) {
                        Toast.makeText(MainActivity.this,
                                "Alle Berechtigungen sind bereits erlaubt.", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    askPermissions(need.toArray(new String[need.size()]), REQ_BRIDGE,
                            "Berechtigungen");
                }
            });
        }

        /** Oeffnet eine Adresse (z.B. Route, Karte, Webseite) zuverlaessig im Browser. */
        @JavascriptInterface
        public void openExternalUrl(final String url) {
            runOnUiThread(new Runnable() {
                public void run() {
                    openLink(url);
                }
            });
        }

        @JavascriptInterface
        public void startScreenShare() {
            runOnUiThread(new Runnable() {
                public void run() {
                    if (Build.VERSION.SDK_INT < 21) {
                        notifyScreenShareState(false,
                                "Bildschirmfreigabe braucht Android 5 oder neuer.");
                        return;
                    }
                    try {
                        MediaProjectionManager manager = (MediaProjectionManager) getSystemService(
                                Context.MEDIA_PROJECTION_SERVICE);
                        if (manager == null) {
                            notifyScreenShareState(false, "Bildschirmfreigabe nicht verfuegbar.");
                            return;
                        }
                        if (screenShareActive) {
                            // Alte Freigabe stoppen, bevor neu gefragt wird.
                            Intent stop = new Intent(MainActivity.this, CallForegroundService.class);
                            stop.setAction(CallForegroundService.ACTION_STOP_SCREEN);
                            try {
                                startService(stop);
                            } catch (Exception ignored) {
                            }
                        }
                        screenSharePending = true;
                        startActivityForResult(manager.createScreenCaptureIntent(), REQ_SCREEN);
                    } catch (Exception exc) {
                        screenSharePending = false;
                        notifyScreenShareState(false,
                                "Bildschirmfreigabe konnte nicht gestartet werden: "
                                        + safeError(exc));
                    }
                }
            });
        }

        /** Stream-Einstellungen (FPS/Breite/Qualitaet) fuer die Bildschirmfreigabe. */
        @JavascriptInterface
        public void setScreenShareConfig(final int fps, final int width, final int quality) {
            runOnUiThread(new Runnable() {
                public void run() {
                    final int f = Math.max(1, Math.min(30, fps));
                    final int w = Math.max(320, Math.min(1920, width));
                    final int q = Math.max(20, Math.min(95, quality));
                    try {
                        getSharedPreferences("jarvis_stream", MODE_PRIVATE).edit()
                                .putInt("fps", f)
                                .putInt("width", w)
                                .putInt("quality", q)
                                .apply();
                    } catch (Exception ignored) {
                    }
                    try {
                        CallForegroundService.applyStreamConfig(f, w, q);
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        @JavascriptInterface
        public void stopScreenShare() {
            runOnUiThread(new Runnable() {
                public void run() {
                    try {
                        boolean wasActive = screenShareActive || screenSharePending;
                        screenSharePending = false;
                        Intent stop = new Intent(MainActivity.this, CallForegroundService.class);
                        stop.setAction(CallForegroundService.ACTION_STOP_SCREEN);
                        try {
                            startService(stop);
                        } catch (Exception ignored) {
                        }
                        if (!screenShareActive && wasActive) {
                            notifyScreenShareState(false, "");
                        }
                    } catch (Exception exc) {
                        notifyScreenShareState(false, "");
                    }
                }
            });
        }

        @JavascriptInterface
        public void setCallAudio(final boolean active) {
            runOnUiThread(new Runnable() {
                public void run() {
                    callAudioActive = active;
                    try {
                        if (audioManager != null) {
                            if (active) {
                                audioManager.setMode(AudioManager.MODE_IN_COMMUNICATION);
                                audioManager.setSpeakerphoneOn(speakerphoneOn);
                            } else {
                                audioManager.setSpeakerphoneOn(false);
                                audioManager.setMode(AudioManager.MODE_NORMAL);
                            }
                        }
                    } catch (Exception ignored) {
                    }
                    try {
                        Intent svc = new Intent(MainActivity.this, CallForegroundService.class);
                        if (active) {
                            // Mikrofon-Foreground nur mit erteilter Berechtigung starten.
                            if (Build.VERSION.SDK_INT >= 23
                                    && !granted(Manifest.permission.RECORD_AUDIO)) {
                                return;
                            }
                            svc.setAction(CallForegroundService.ACTION_START_CALL);
                            if (Build.VERSION.SDK_INT >= 26) {
                                startForegroundService(svc);
                            } else {
                                startService(svc);
                            }
                        } else {
                            svc.setAction(CallForegroundService.ACTION_STOP_CALL);
                            startService(svc);
                        }
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        @JavascriptInterface
        public void setSpeakerphone(final boolean on) {
            runOnUiThread(new Runnable() {
                public void run() {
                    try {
                        speakerphoneOn = on;
                        if (audioManager == null) return;
                        if (callAudioActive) {
                            audioManager.setMode(AudioManager.MODE_IN_COMMUNICATION);
                        }
                        audioManager.setSpeakerphoneOn(on);
                    } catch (Exception ignored) {
                    }
                }
            });
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        sInstance = this;
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        audioManager = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#050403"));
        setContentView(root);

        bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(100);
        bar.setVisibility(View.GONE);
        FrameLayout.LayoutParams barLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(2));
        barLp.gravity = Gravity.TOP;
        root.addView(bar, barLp);

        CookieManager.getInstance().setAcceptCookie(true);

        String saved = prefs().getString(KEY_URL, "");
        String url = normalizeUrl(saved);
        if (url.isEmpty()) {
            if (saved != null && !saved.trim().isEmpty()) {
                // Ungueltige Alt-Eingabe nicht wieder anzeigen.
                prefs().edit().remove(KEY_URL).apply();
            }
            showSetup(null);
            return;
        }
        if (url.equals(LEGACY_DEFAULT_URL)) {
            // Alte Standard-IP automatisch auf den aktuellen PC umstellen.
            url = DEFAULT_URL;
        }
        if (!url.equals(saved)) {
            prefs().edit().putString(KEY_URL, url).apply();
        }
        String trustRaw = prefs().getString(KEY_TRUST, "");
        String trust = normalizeUrl(trustRaw);
        if (trust.equals(LEGACY_DEFAULT_URL)) {
            trust = DEFAULT_URL;
        }
        if (!trust.isEmpty() && !trust.equals(trustRaw)) {
            prefs().edit().putString(KEY_TRUST, trust).apply();
        } else if (!trustRaw.isEmpty() && trust.isEmpty()) {
            prefs().edit().remove(KEY_TRUST).apply();
        }
        openWeb(url);
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    private int dp(int value) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value,
                getResources().getDisplayMetrics());
    }

    // ------------------------------------------------------------------
    // Adresse einstellen
    // ------------------------------------------------------------------
    private void showSetup(String error) {
        if (web != null) {
            root.removeView(web);
            web.destroy();
            web = null;
        }
        root.removeAllViews();
        if (bar != null) {
            FrameLayout.LayoutParams barLp = new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(2));
            barLp.gravity = Gravity.TOP;
            root.addView(bar, barLp);
        }

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(24), dp(48), dp(24), dp(24));
        box.setBackgroundColor(Color.parseColor("#050403"));

        LinearLayout.LayoutParams full = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);

        TextView title = new TextView(this);
        title.setText("Jarvis");
        title.setTextColor(Color.parseColor("#e3a55c"));
        title.setTextSize(30);
        title.setGravity(Gravity.CENTER);
        box.addView(title, full);

        TextView sub = new TextView(this);
        sub.setText("Adresse deines PCs");
        sub.setTextColor(Color.parseColor("#7eb2c7"));
        sub.setTextSize(13);
        sub.setGravity(Gravity.CENTER);
        sub.setPadding(0, dp(4), 0, dp(24));
        box.addView(sub, full);

        final EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        String saved = normalizeUrl(prefs().getString(KEY_URL, ""));
        input.setText(saved.isEmpty() ? DEFAULT_URL : saved);
        input.setTextColor(Color.WHITE);
        input.setTextSize(16);
        box.addView(input, full);

        TextView hint = new TextView(this);
        hint.setText("Beispiele:\n"
                + "100.74.70.90                      (Tailscale-IP)\n"
                + "nobara-pc.tail0c6682.ts.net       (Tailscale-Name)\n"
                + "192.168.1.50                      (WLAN)\n\n"
                + "Port 8537 und https werden automatisch ergaenzt.\n"
                + "http://192.168.1.50:8538 nur fuer den HTTP-Fallback.\n\n"
                + "Das selbstaendige Zertifikat von Jarvis wird beim ersten "
                + "Verbinden einmal bestaetigt.");
        hint.setTextColor(Color.parseColor("#8a8f98"));
        hint.setTextSize(12);
        hint.setPadding(0, dp(16), 0, dp(20));
        box.addView(hint, full);

        if (error != null) {
            TextView err = new TextView(this);
            err.setText(error);
            err.setTextColor(Color.parseColor("#e06c6c"));
            err.setTextSize(12);
            err.setPadding(0, 0, 0, dp(12));
            box.addView(err, full);
        }

        Button go = new Button(this);
        go.setText("Verbinden");
        go.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                String value = normalizeUrl(input.getText().toString());
                if (value.isEmpty()) {
                    Toast.makeText(MainActivity.this,
                            "Bitte eine gueltige Adresse eingeben, z. B. 100.74.70.90",
                            Toast.LENGTH_SHORT).show();
                    return;
                }
                prefs().edit().putString(KEY_URL, value).apply();
                openWeb(value);
            }
        });
        box.addView(go, full);

        root.addView(box, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.CENTER_VERTICAL));
    }

    // ------------------------------------------------------------------
    // WebView
    // ------------------------------------------------------------------
    private void openWeb(String url) {
        String targetUrl = normalizeUrl(url);
        if (targetUrl.isEmpty()) {
            showSetup("Bitte Adresse pruefen.");
            return;
        }
        url = targetUrl;
        prefs().edit().putString(KEY_URL, url).apply();
        root.removeAllViews();
        if (bar != null) {
            FrameLayout.LayoutParams barLp = new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(2));
            barLp.gravity = Gravity.TOP;
            root.addView(bar, barLp);
        }

        status = new TextView(this);
        status.setTextColor(Color.parseColor("#e3a55c"));
        status.setTextSize(14);
        status.setGravity(Gravity.CENTER);
        status.setPadding(dp(24), dp(24), dp(24), dp(24));
        status.setText("Verbinde ...");
        FrameLayout.LayoutParams statusLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.CENTER);
        root.addView(status, statusLp);

        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#050403"));
        web.addJavascriptInterface(new AndroidBridge(), "JarvisAndroid");
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setGeolocationEnabled(true);
        s.setAllowFileAccess(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setTextZoom(100);
        s.setAllowContentAccess(true);
        s.setJavaScriptCanOpenWindowsAutomatically(true);
        // Immer die aktuelle Oberflaeche vom PC laden (keine alte WebView-Kopie).
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        if (Build.VERSION.SDK_INT >= 21) {
            s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        }

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int progress) {
                bar.setProgress(progress);
                bar.setVisibility(progress >= 100 ? View.GONE : View.VISIBLE);
            }

            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(new Runnable() {
                    public void run() {
                        grantWebPermission(request);
                    }
                });
            }

            @Override
            public void onGeolocationPermissionsShowPrompt(
                    final String origin, final GeolocationPermissions.Callback callback) {
                runOnUiThread(new Runnable() {
                    public void run() {
                        if (granted(Manifest.permission.ACCESS_FINE_LOCATION)
                                || granted(Manifest.permission.ACCESS_COARSE_LOCATION)) {
                            callback.invoke(origin, true, false);
                            return;
                        }
                        pendingGeoCallback = callback;
                        pendingGeoOrigin = origin;
                        requestPermissions(new String[]{
                                Manifest.permission.ACCESS_FINE_LOCATION,
                                Manifest.permission.ACCESS_COARSE_LOCATION}, REQ_GEO);
                    }
                });
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (fileCallback != null) {
                    fileCallback.onReceiveValue(null);
                }
                fileCallback = callback;
                Intent intent;
                try {
                    intent = params.createIntent();
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                } catch (Exception exc) {
                    intent = new Intent(Intent.ACTION_GET_CONTENT);
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType("*/*");
                }
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, false);
                try {
                    startActivityForResult(Intent.createChooser(intent, "Datei waehlen"), REQ_FILE);
                } catch (Exception exc) {
                    fileCallback = null;
                    Toast.makeText(MainActivity.this, "Keine Dateiauswahl verfuegbar",
                            Toast.LENGTH_SHORT).show();
                    return false;
                }
                return true;
            }
        });

        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedSslError(WebView view, final SslErrorHandler handler,
                                           SslError error) {
                String rawTarget = (error == null || error.getUrl() == null)
                        ? "" : error.getUrl();
                String targetOrigin = normalizeUrl(rawTarget);
                final String originToTrust = normalizeUrl(prefs().getString(KEY_URL, ""));
                // Nur das eigene Jarvis-Zertifikat darf bestaetigt werden.
                // Fremde Seiten mit Zertifikatsfehler werden nie fortgesetzt.
                if (originToTrust.isEmpty() || !originToTrust.equals(targetOrigin)) {
                    handler.cancel();
                    return;
                }
                String trustedOrigin = normalizeUrl(prefs().getString(KEY_TRUST, ""));
                if (!trustedOrigin.isEmpty() && !originToTrust.isEmpty()
                        && trustedOrigin.equals(originToTrust)) {
                    handler.proceed();
                    return;
                }
                if (showingDialog) {
                    handler.cancel();
                    return;
                }
                showingDialog = true;
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("Zertifikat von Jarvis")
                        .setMessage("Der PC nutzt ein eigenes Zertifikat"
                                + (originToTrust.isEmpty() ? "" : " (" + originToTrust + ")")
                                + ". Nur bestaetigen, wenn die Adresse wirklich dein PC ist.")
                        .setPositiveButton("Immer erlauben", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                showingDialog = false;
                                if (originToTrust.isEmpty()) {
                                    handler.cancel();
                                    return;
                                }
                                prefs().edit().putString(KEY_TRUST, originToTrust).apply();
                                handler.proceed();
                            }
                        })
                        .setNegativeButton("Abbrechen", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                showingDialog = false;
                                handler.cancel();
                            }
                        })
                        .setCancelable(false)
                        .show();
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                if (status != null) {
                    status.setText("");
                }
                notifyPermissionsChanged();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                if (Build.VERSION.SDK_INT >= 23 && request != null && !request.isForMainFrame()) {
                    return;
                }
                connectionProblem(error == null ? "" : String.valueOf(error.getDescription()));
            }

            @Override
            public void onReceivedError(WebView view, int errorCode, String description,
                                        String failingUrl) {
                if (Build.VERSION.SDK_INT >= 23) {
                    return;
                }
                connectionProblem(description == null ? "" : description);
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (Build.VERSION.SDK_INT >= 21 && request != null) {
                    return openExternally(request.getUrl());
                }
                return false;
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return openExternally(Uri.parse(url));
            }
        });

        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // Downloads (z.B. APK, Dateien) im Browser oeffnen - in der WebView
        // wuerde sonst nichts passieren.
        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent,
                                        String contentDisposition, String mimetype,
                                        long contentLength) {
                openLink(url);
            }
        });

        web.loadUrl(url);
    }

    /** Links auf andere Seiten (z.B. Hilfe, Karten, Routen) im Browser oeffnen. */
    private boolean openExternally(Uri uri) {
        if (uri == null) {
            return false;
        }
        String scheme = String.valueOf(uri.getScheme() == null ? "" : uri.getScheme())
                .toLowerCase(Locale.US);
        if (scheme.isEmpty() || scheme.equals("javascript") || scheme.equals("about")
                || scheme.equals("data") || scheme.equals("blob")
                || scheme.equals("file") || scheme.equals("content")) {
            return false;
        }
        String current = normalizeUrl(prefs().getString(KEY_URL, ""));
        if (scheme.equals("http") || scheme.equals("https")) {
            String normalizedTarget = normalizeUrl(uri.toString());
            if (!current.isEmpty() && normalizedTarget.equals(current)) {
                return false;
            }
        }
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
            return true;
        } catch (Exception exc) {
            if (scheme.equals("http") || scheme.equals("https")) {
                try {
                    startActivity(Intent.createChooser(
                            new Intent(Intent.ACTION_VIEW, uri), "Browser waehlen")
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                    return true;
                } catch (Exception ignored) {
                }
            }
            Toast.makeText(MainActivity.this,
                    "Kein Programm fuer diesen Link gefunden.", Toast.LENGTH_SHORT).show();
            return false;
        }
    }

    private void openLink(String rawUrl) {
        String value = rawUrl == null ? "" : rawUrl.trim();
        if (value.isEmpty()) {
            return;
        }
        Uri uri;
        try {
            uri = Uri.parse(value);
        } catch (Exception exc) {
            return;
        }
        openExternally(uri);
    }

    // ------------------------------------------------------------------
    // Berechtigungen: Status, Anfrage, dauerhaft verweigert
    // ------------------------------------------------------------------
    private String permissionStatusJson() {
        JSONObject o = new JSONObject();
        try {
            o.put("native", true);
            o.put("location", granted(Manifest.permission.ACCESS_FINE_LOCATION)
                    || granted(Manifest.permission.ACCESS_COARSE_LOCATION));
            o.put("fine", granted(Manifest.permission.ACCESS_FINE_LOCATION));
            o.put("coarse", granted(Manifest.permission.ACCESS_COARSE_LOCATION));
            o.put("camera", granted(Manifest.permission.CAMERA));
            o.put("microphone", granted(Manifest.permission.RECORD_AUDIO));
            o.put("notifications", Build.VERSION.SDK_INT < 33
                    || granted("android.permission.POST_NOTIFICATIONS"));
            o.put("sdk", Build.VERSION.SDK_INT);
        } catch (Exception ignored) {
        }
        return o.toString();
    }

    private boolean askedBefore(String permission) {
        return prefs().getBoolean("asked_" + permission, false);
    }

    private void markAsked(String[] permissions) {
        SharedPreferences.Editor editor = prefs().edit();
        for (String permission : permissions) {
            editor.putBoolean("asked_" + permission, true);
        }
        editor.apply();
    }

    private boolean permanentlyDenied(String permission) {
        if (Build.VERSION.SDK_INT < 23 || granted(permission)) {
            return false;
        }
        return askedBefore(permission)
                && !shouldShowRequestPermissionRationale(permission);
    }

    private List<String> permanentlyDeniedPermissions(String[] permissions) {
        List<String> blocked = new ArrayList<String>();
        for (String permission : permissions) {
            if (permanentlyDenied(permission)) {
                blocked.add(permission);
            }
        }
        return blocked;
    }

    private void askPermissions(final String[] permissions, final int requestCode,
                                final String label) {
        // Schon blockierte Berechtigungen ueberspringen und den Rest normal
        // anfragen. Ist alles blockiert, direkt die App-Einstellungen anbieten.
        List<String> blocked = permanentlyDeniedPermissions(permissions);
        List<String> askable = new ArrayList<String>();
        for (String permission : permissions) {
            if (!blocked.contains(permission)) {
                askable.add(permission);
            }
        }
        if (askable.isEmpty()) {
            openPermissionSettingsDialog(label
                    + " ist in den Android-Einstellungen blockiert. Bitte dort erlauben.");
            return;
        }
        final String[] toAsk = askable.toArray(new String[askable.size()]);
        markAsked(toAsk);
        try {
            requestPermissions(toAsk, requestCode);
        } catch (Exception exc) {
            Toast.makeText(MainActivity.this,
                    "Berechtigungsdialog konnte nicht geoeffnet werden.",
                    Toast.LENGTH_LONG).show();
        }
    }

    private void openPermissionSettingsDialog(String message) {
        if (isFinishing()) {
            return;
        }
        new AlertDialog.Builder(MainActivity.this)
                .setTitle("Berechtigung fehlt")
                .setMessage(message)
                .setPositiveButton("Einstellungen oeffnen",
                        new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                try {
                                    Intent intent = new Intent(
                                            Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                            Uri.parse("package:" + getPackageName()));
                                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                                    startActivity(intent);
                                } catch (Exception ignored) {
                                }
                            }
                        })
                .setNegativeButton("Spaeter", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int which) {
                    }
                })
                .show();
    }

    private void notifyPermissionsChanged() {
        WebView view = web;
        if (view == null) {
            return;
        }
        try {
            String status = permissionStatusJson();
            String js = "(function(){var d=" + status + ";try{"
                    + "window.__jarvisPermissionsChanged&&window.__jarvisPermissionsChanged(d);"
                    + "}catch(e){}try{"
                    + "window.dispatchEvent(new CustomEvent('jarvis:permissions',{detail:d}));"
                    + "}catch(e){}})();";
            view.evaluateJavascript(js, null);
        } catch (Exception ignored) {
        }
    }

    /**
     * Normalisiert eine Serveradresse auf ihre Origin (Schema + Host + Port).
     *
     * Eine nackte IP/Domain bekommt https und Port 8537; http auf 8537 wird
     * zu https (auf 8537 lauscht kein Klartext-HTTP); nur der ausdrueckliche
     * HTTP-Fallback auf 8538 bleibt http. Pfade/Query werden verworfen.
     */
    private static String normalizeUrl(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.isEmpty()) {
            return "";
        }
        String scheme = "";
        String rest = value;
        int sep = value.indexOf("://");
        if (sep >= 0) {
            scheme = value.substring(0, sep).toLowerCase(Locale.US);
            rest = value.substring(sep + 3);
        }
        if (!scheme.isEmpty() && !scheme.equals("http") && !scheme.equals("https")) {
            return "";
        }
        if (rest.startsWith("//")) {
            rest = rest.substring(2);
        }
        int end = rest.length();
        for (int i = 0; i < rest.length(); i++) {
            char c = rest.charAt(i);
            if (c == '/' || c == '?' || c == '#') {
                end = i;
                break;
            }
        }
        String authority = rest.substring(0, end);
        int at = authority.lastIndexOf('@');
        if (at >= 0) {
            authority = authority.substring(at + 1);
        }
        if (authority.isEmpty()) {
            return "";
        }
        String host;
        int port = -1;
        if (authority.startsWith("[")) {
            int close = authority.indexOf(']');
            if (close <= 1) {
                return "";
            }
            host = authority.substring(0, close + 1);
            String tail = authority.substring(close + 1);
            if (!tail.isEmpty()) {
                if (!tail.startsWith(":") || tail.length() == 1) {
                    return "";
                }
                port = parsePort(tail.substring(1));
                if (port < 0) {
                    return "";
                }
            }
        } else {
            int firstColon = authority.indexOf(':');
            int lastColon = authority.lastIndexOf(':');
            if (firstColon >= 0 && firstColon != lastColon) {
                // IPv6-Literal ohne Klammern.
                host = "[" + authority + "]";
            } else if (lastColon >= 0) {
                host = authority.substring(0, lastColon);
                String portPart = authority.substring(lastColon + 1);
                if (!portPart.isEmpty()) {
                    port = parsePort(portPart);
                    if (port < 0) {
                        return "";
                    }
                }
            } else {
                host = authority;
            }
        }
        host = host.trim();
        if (host.isEmpty()) {
            return "";
        }
        host = host.toLowerCase(Locale.US);
        if (scheme.isEmpty()) {
            scheme = (port == PORT_HTTP) ? "http" : "https";
        } else if (scheme.equals("http") && (port <= 0 || port == PORT_HTTPS)) {
            scheme = "https";
        }
        if (port <= 0) {
            port = scheme.equals("http") ? PORT_HTTP : PORT_HTTPS;
        }
        return scheme + "://" + host + ":" + port;
    }

    private static int parsePort(String text) {
        try {
            int port = Integer.parseInt(text);
            if (port >= 1 && port <= 65535) {
                return port;
            }
        } catch (NumberFormatException ignored) {
        }
        return -1;
    }

    private static String hostOf(String url) {
        return normalizeUrl(url);
    }

    private void connectionProblem(final String description) {
        runOnUiThread(new Runnable() {
            public void run() {
                if (isFinishing()) {
                    return;
                }
                String target = prefs().getString(KEY_URL, "");
                if (status != null) {
                    status.setText("Keine Verbindung zu\n" + target
                            + "\n\nLaeuft Jarvis am PC? Tailscale aktiv?");
                }
                if (showingDialog) {
                    return;
                }
                showingDialog = true;
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("Keine Verbindung")
                        .setMessage((description.isEmpty() ? "Der PC antwortet nicht." : description)
                                + "\n\nLaeuft Jarvis auf dem PC und ist Tailscale/WLAN aktiv?")
                        .setPositiveButton("Erneut versuchen", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                showingDialog = false;
                                if (web != null) {
                                    web.reload();
                                }
                            }
                        })
                        .setNeutralButton("Adresse", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                showingDialog = false;
                                showSetup("Bitte Adresse pruefen.");
                            }
                        })
                        .setNegativeButton("Spaeter", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                showingDialog = false;
                            }
                        })
                        .show();
            }
        });
    }

    // ------------------------------------------------------------------
    // Mikrofon / Kamera aus der Webseite
    // ------------------------------------------------------------------
    private boolean resourceWanted(PermissionRequest request, String resource) {
        for (String item : request.getResources()) {
            if (item.equals(resource)) {
                return true;
            }
        }
        return false;
    }

    private boolean granted(String permission) {
        return checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    @TargetApi(21)
    private void grantWebPermission(PermissionRequest request) {
        List<String> need = new ArrayList<String>();
        if (resourceWanted(request, PermissionRequest.RESOURCE_VIDEO_CAPTURE)
                && !granted(Manifest.permission.CAMERA)) {
            need.add(Manifest.permission.CAMERA);
        }
        if (resourceWanted(request, PermissionRequest.RESOURCE_AUDIO_CAPTURE)
                && !granted(Manifest.permission.RECORD_AUDIO)) {
            need.add(Manifest.permission.RECORD_AUDIO);
        }
        if (!need.isEmpty()) {
            if (pendingPermission != null) {
                try {
                    pendingPermission.deny();
                } catch (Exception ignored) {
                }
            }
            pendingPermission = request;
            String[] needed = need.toArray(new String[need.size()]);
            List<String> blocked = permanentlyDeniedPermissions(needed);
            if (!blocked.isEmpty()) {
                pendingPermission = null;
                try {
                    request.deny();
                } catch (Exception ignored) {
                }
                openPermissionSettingsDialog("Kamera/Mikrofon ist in den Android-Einstellungen blockiert. Bitte dort erlauben.");
                return;
            }
            markAsked(needed);
            requestPermissions(needed, REQ_PERM);
            return;
        }
        try {
            request.grant(request.getResources());
        } catch (Exception exc) {
            try {
                request.deny();
            } catch (Exception ignored) {
            }
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == REQ_BRIDGE) {
            boolean allGranted = results.length > 0;
            boolean anyGranted = false;
            for (int result : results) {
                if (result == PackageManager.PERMISSION_GRANTED) {
                    anyGranted = true;
                } else {
                    allGranted = false;
                }
            }
            String msg;
            if (allGranted) {
                msg = "Berechtigung erteilt.";
            } else if (anyGranted) {
                msg = "Einige Berechtigungen fehlen noch. Bitte im Panel \u201eBerechtigungen\u201c erlauben.";
            } else if ("location".equals(lastBridgeRequest)) {
                msg = "Standort-Berechtigung fehlt. Bitte in den App-Einstellungen erlauben.";
            } else if ("media".equals(lastBridgeRequest)) {
                msg = "Kamera/Mikrofon-Berechtigung fehlt. Bitte in den App-Einstellungen erlauben.";
            } else {
                msg = "Berechtigung fehlt. Bitte in den App-Einstellungen erlauben.";
            }
            Toast.makeText(MainActivity.this, msg, Toast.LENGTH_LONG).show();
            notifyPermissionsChanged();
            if (!allGranted) {
                List<String> blocked = permanentlyDeniedPermissions(permissions == null
                        ? new String[0] : permissions);
                if (!blocked.isEmpty()) {
                    openPermissionSettingsDialog("Mindestens eine Berechtigung ist in den "
                            + "Android-Einstellungen blockiert. Bitte dort erlauben.");
                }
            }
            return;
        }
        if (requestCode == REQ_GEO) {
            GeolocationPermissions.Callback callback = pendingGeoCallback;
            String origin = pendingGeoOrigin;
            pendingGeoCallback = null;
            pendingGeoOrigin = null;
            if (callback == null) {
                return;
            }
            boolean any = false;
            for (int result : results) {
                if (result == PackageManager.PERMISSION_GRANTED) {
                    any = true;
                }
            }
            try {
                callback.invoke(origin, any, false);
            } catch (Exception ignored) {
            }
            if (!any) {
                boolean canAskAgain = Build.VERSION.SDK_INT < 23
                        || shouldShowRequestPermissionRationale(Manifest.permission.ACCESS_FINE_LOCATION)
                        || shouldShowRequestPermissionRationale(Manifest.permission.ACCESS_COARSE_LOCATION);
                Toast.makeText(MainActivity.this,
                        canAskAgain
                                ? "Standort-Berechtigung fehlt. Bitte erlauben."
                                : "Standort-Berechtigung fehlt. Bitte in den App-Einstellungen erlauben.",
                        Toast.LENGTH_LONG).show();
                if (!canAskAgain) {
                    openPermissionSettingsDialog("Standort-Berechtigung ist in den "
                            + "Android-Einstellungen blockiert. Bitte dort erlauben.");
                }
            }
            notifyPermissionsChanged();
            return;
        }
        if (requestCode != REQ_PERM) {
            return;
        }
        PermissionRequest request = pendingPermission;
        pendingPermission = null;
        if (request == null) {
            return;
        }
        boolean all = results.length > 0;
        for (int result : results) {
            if (result != PackageManager.PERMISSION_GRANTED) {
                all = false;
            }
        }
        try {
            if (all) {
                request.grant(request.getResources());
            } else {
                request.deny();
            }
        } catch (Exception ignored) {
        }
        notifyPermissionsChanged();
        if (!all) {
            List<String> blocked = permanentlyDeniedPermissions(permissions == null
                    ? new String[0] : permissions);
            if (!blocked.isEmpty()) {
                openPermissionSettingsDialog("Kamera/Mikrofon ist in den Android-Einstellungen "
                        + "blockiert. Bitte dort erlauben.");
            }
        }
    }

    // ------------------------------------------------------------------
    // Datei-Upload aus der Webseite
    // ------------------------------------------------------------------
    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_SCREEN) {
            boolean stillWanted = screenSharePending;
            screenSharePending = false;
            if (resultCode == RESULT_OK && data != null && stillWanted) {
                try {
                    Intent svc = new Intent(this, CallForegroundService.class);
                    svc.setAction(CallForegroundService.ACTION_START_SCREEN);
                    svc.putExtra(CallForegroundService.EXTRA_RESULT_CODE, resultCode);
                    svc.putExtra(CallForegroundService.EXTRA_RESULT_DATA, data);
                    if (Build.VERSION.SDK_INT >= 26) {
                        startForegroundService(svc);
                    } else {
                        startService(svc);
                    }
                } catch (Exception exc) {
                    notifyScreenShareState(false,
                            "Bildschirmfreigabe konnte nicht gestartet werden: "
                                    + safeError(exc));
                }
            } else if (resultCode == RESULT_OK && data != null) {
                // Freigabe wurde per stopScreenShare() abgebrochen.
                notifyScreenShareState(false, "");
            } else {
                notifyScreenShareState(false, "Bildschirmfreigabe wurde abgebrochen.");
            }
            return;
        }
        if (requestCode != REQ_FILE) {
            super.onActivityResult(requestCode, resultCode, data);
            return;
        }
        if (fileCallback == null) {
            return;
        }
        Uri[] result = null;
        if (resultCode == RESULT_OK && data != null) {
            if (data.getClipData() != null) {
                int count = data.getClipData().getItemCount();
                result = new Uri[count];
                for (int i = 0; i < count; i++) {
                    result[i] = data.getClipData().getItemAt(i).getUri();
                }
            } else if (data.getData() != null) {
                result = new Uri[]{data.getData()};
            }
        }
        fileCallback.onReceiveValue(result);
        fileCallback = null;
    }

    // ------------------------------------------------------------------
    // Leben und Zurueck
    // ------------------------------------------------------------------
    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) {
            web.onResume();
            web.resumeTimers();
            notifyPermissionsChanged();
        }
        immersive();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (web != null) {
            // Waehrend eines Anrufs darf die WebView weder angehalten noch in
            // ihren Timern pausiert werden, sonst bricht die Sprachverbindung
            // ab, sobald der Nutzer die App minimiert.
            if (!callAudioActive && !screenShareActive) {
                web.onPause();
                web.pauseTimers();
            }
        }
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onDestroy() {
        if (sInstance == this) {
            sInstance = null;
        }
        try {
            stopService(new Intent(this, CallForegroundService.class));
        } catch (Exception ignored) {
        }
        if (web != null) {
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            immersive();
        }
    }

    private void immersive() {
        View decor = getWindow().getDecorView();
        decor.setSystemUiVisibility(View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
    }

    @Override
    public void onBackPressed() {
        if (web != null) {
            // Die Web-Oberflaeche darf den Zurueck-Tipp abfangen (z.B. um einen
            // laufenden Anruf zu minimieren, statt ihn zu beenden).
            try {
                web.evaluateJavascript(
                        "(function(){try{return window.__jarvisHandleBack?String(window.__jarvisHandleBack()):'false';}catch(e){return 'false';}})()",
                        new ValueCallback<String>() {
                            @Override
                            public void onReceiveValue(String value) {
                                if ("true".equals(value) || "\"true\"".equals(value)) {
                                    return;
                                }
                                handleBackDefault();
                            }
                        });
                return;
            } catch (Exception ignored) {
            }
        }
        handleBackDefault();
    }

    private void handleBackDefault() {
        // Laeuft ein Anruf (z.B. bereits minimiert), geht die App in den
        // Hintergrund, statt den Anruf per Beenden-Dialog abzubrechen.
        if (callAudioActive) {
            moveTaskToBack(true);
            return;
        }
        if (web != null && web.canGoBack()) {
            web.goBack();
            return;
        }
        new AlertDialog.Builder(this)
                .setItems(new String[]{"Neu laden", "Serveradresse aendern", "App schliessen"},
                        new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                if (which == 0) {
                                    if (web != null) {
                                        web.reload();
                                    }
                                } else if (which == 1) {
                                    showSetup(null);
                                } else {
                                    finish();
                                }
                            }
                        })
                .show();
    }

    // ------------------------------------------------------------------
    // Rueckrufe aus dem CallForegroundService
    // ------------------------------------------------------------------
    static void notifyScreenShareState(final boolean active, final String message) {
        final MainActivity activity = sInstance;
        if (activity == null) {
            return;
        }
        activity.runOnUiThread(new Runnable() {
            public void run() {
                activity.screenShareActive = active;
                activity.screenSharePending = false;
                WebView view = activity.web;
                if (view == null) {
                    return;
                }
                try {
                    String msg = message == null ? "" : message;
                    String js = "window.__jarvisScreenShareState && window.__jarvisScreenShareState("
                            + (active ? "true" : "false") + ","
                            + JSONObject.quote(msg) + ");";
                    view.evaluateJavascript(js, null);
                } catch (Exception ignored) {
                }
            }
        });
    }

    static void deliverPhoneScreenFrame(final String base64Jpeg) {
        final MainActivity activity = sInstance;
        if (activity == null || base64Jpeg == null || base64Jpeg.isEmpty()) {
            return;
        }
        final String safe = base64Jpeg.replaceAll("[^A-Za-z0-9+/=]", "");
        if (safe.isEmpty()) {
            return;
        }
        activity.runOnUiThread(new Runnable() {
            public void run() {
                WebView view = activity.web;
                if (view == null) {
                    return;
                }
                try {
                    view.evaluateJavascript(
                            "window.__jarvisPhoneScreenFrame && window.__jarvisPhoneScreenFrame('"
                                    + safe + "');",
                            null);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private static String safeError(Exception exc) {
        String text = exc == null ? "" : String.valueOf(exc.getMessage());
        if (text == null || text.trim().isEmpty()) {
            text = exc == null ? "Unbekannter Fehler" : exc.getClass().getSimpleName();
        }
        return text;
    }
}
