package de.octofiles.jarvis.location;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.os.IBinder;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;

/**
 * Sichtbarer Vordergrunddienst: nimmt nur im lokalen Netz Anfragen von Jarvis an
 * und liefert dann einen frischen Standort. Kein Timer, kein Verlauf, keine
 * ausgehende Internetverbindung.
 *
 * Der Zugriff ist mit einem Token geschuetzt, das beim Build in die App kommt.
 */
public class LocationService extends Service {

    static final int PORT = 8765;
    private static final String CHANNEL_ID = "jarvis_location";
    private static final String STOP_ACTION = "de.octofiles.jarvis.location.STOP";
    private static final String TOKEN = "__JARVIS_TOKEN__";
    private static final int MAX_CLIENTS = 4;
    private static final int READ_TIMEOUT_MS = 4000;
    private static final int MAX_REQUEST_BYTES = 2048;
    private static final int MAX_HEAD_BYTES = 8192;

    private static volatile boolean running = false;

    private volatile boolean active = false;
    private ServerSocket server;
    private Thread serverThread;
    private ExecutorService clients;
    private final Semaphore slots = new Semaphore(MAX_CLIENTS);

    static boolean isRunning() {
        return running;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        if (nm != null) {
            NotificationChannel ch = new NotificationChannel(
                    CHANNEL_ID, "Jarvis Standort", NotificationManager.IMPORTANCE_LOW);
            ch.setDescription("Zeigt an, dass Jarvis den Standort auf Anfrage abfragen kann.");
            nm.createNotificationChannel(ch);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP_ACTION.equals(intent.getAction())) {
            stopSelf();
            return START_NOT_STICKY;
        }
        startForeground(1, buildNotification(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION);
        running = true;
        if (!active) {
            startServer();
        }
        return START_NOT_STICKY;
    }

    private Notification buildNotification() {
        Intent stop = new Intent(this, LocationService.class);
        stop.setAction(STOP_ACTION);
        PendingIntent pi = PendingIntent.getService(this, 0, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = new Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.ic_menu_mylocation)
                .setContentTitle("Jarvis Standort")
                .setContentText("Bereit - Jarvis fragt nur auf Anfrage.")
                .setOngoing(true)
                .addAction(0, "Stoppen", pi);
        return b.build();
    }

    private void startServer() {
        active = true;
        running = true;
        clients = Executors.newCachedThreadPool();
        serverThread = new Thread(new Runnable() {
            @Override
            public void run() {
                serve();
            }
        }, "jarvis-location-http");
        serverThread.setDaemon(true);
        serverThread.start();
    }

    private void serve() {
        try {
            server = new ServerSocket();
            server.setReuseAddress(true);
            server.bind(new InetSocketAddress(PORT));
        } catch (Throwable t) {
            active = false;
            running = false;
            stopSelf();
            return;
        }
        while (active) {
            final Socket client;
            try {
                client = server.accept();
            } catch (Throwable t) {
                if (!active) {
                    break;
                }
                continue;
            }
            if (!slots.tryAcquire()) {
                try {
                    respond(client, 503, "{\"ok\":false,\"error\":\"busy\"}");
                } catch (Throwable ignored) {
                }
                closeQuietly(client);
                continue;
            }
            try {
                clients.execute(new Runnable() {
                    @Override
                    public void run() {
                        try {
                            handleClient(client);
                        } finally {
                            closeQuietly(client);
                            slots.release();
                        }
                    }
                });
            } catch (Throwable t) {
                closeQuietly(client);
                slots.release();
            }
        }
    }

    /**
     * Liest den kompletten Request-Kopf (bis zur Leerzeile) begrenzt auf 8192
     * Bytes und insgesamt 4 Sekunden. So bleibt kein Header im Socket liegen,
     * der beim Schliessen ein TCP-Reset und damit einen Datenverlust ausloest.
     * Rueckgabe: erste Zeile (Request-Zeile) oder null.
     */
    private String readRequestLine(Socket client) throws Exception {
        InputStream in = client.getInputStream();
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        long deadline = System.currentTimeMillis() + READ_TIMEOUT_MS;
        int prev1 = -1;
        int prev2 = -1;
        int prev3 = -1;
        boolean complete = false;
        while (!complete) {
            long remaining = deadline - System.currentTimeMillis();
            if (remaining <= 0) {
                return null;
            }
            client.setSoTimeout((int) Math.max(1L, remaining));
            int b = in.read();
            if (b == -1) {
                return null;
            }
            if (head.size() >= MAX_HEAD_BYTES) {
                return null;
            }
            head.write(b);
            if (b == '\n' && (prev1 == '\n'
                    || (prev1 == '\r' && prev2 == '\n' && prev3 == '\r'))) {
                complete = true;
            }
            prev3 = prev2;
            prev2 = prev1;
            prev1 = b;
        }
        byte[] raw = head.toByteArray();
        int end = raw.length;
        for (int i = 0; i < raw.length; i++) {
            if (raw[i] == '\r' || raw[i] == '\n') {
                end = i;
                break;
            }
        }
        if (end == 0 || end > MAX_REQUEST_BYTES) {
            return null;
        }
        return new String(raw, 0, end, StandardCharsets.UTF_8);
    }

    private void handleClient(Socket client) {
        try {
            String request = readRequestLine(client);
            if (request == null || request.length() > MAX_REQUEST_BYTES) {
                respond(client, 400, "{\"ok\":false,\"error\":\"bad_request\"}");
                return;
            }
            String[] parts = request.split(" ");
            if (parts.length < 2 || !"GET".equals(parts[0])) {
                respond(client, 405, "{\"ok\":false,\"error\":\"method_not_allowed\"}");
                return;
            }
            String target = parts[1];
            int qi = target.indexOf('?');
            String path = qi >= 0 ? target.substring(0, qi) : target;
            String query = qi >= 0 ? target.substring(qi + 1) : "";
            if (!"/standort".equals(path) && !"/location".equals(path)) {
                respond(client, 404, "{\"ok\":false,\"error\":\"not_found\"}");
                return;
            }
            String given = "";
            for (String pair : query.split("&")) {
                int eq = pair.indexOf('=');
                if (eq > 0 && "token".equals(pair.substring(0, eq))) {
                    given = URLDecoder.decode(pair.substring(eq + 1),
                            StandardCharsets.UTF_8.name());
                    break;
                }
            }
            if (TOKEN.isEmpty() || TOKEN.startsWith("__JARVIS")
                    || !MessageDigest.isEqual(TOKEN.getBytes(StandardCharsets.UTF_8),
                    given.getBytes(StandardCharsets.UTF_8))) {
                respond(client, 403, "{\"ok\":false,\"error\":\"forbidden\"}");
                return;
            }
            LocationFetcher.Result r = LocationFetcher.fetch(
                    getApplicationContext(), true);
            String body;
            if (r.error != null && !r.error.isEmpty()) {
                body = "{\"ok\":false,\"error\":\"" + r.error + "\"}";
            } else if (r.location == null) {
                body = "{\"ok\":false,\"error\":\"error\"}";
            } else {
                Location loc = r.location;
                long ageMs = Math.max(0L, System.currentTimeMillis() - loc.getTime());
                String provider = loc.getProvider() == null ? ""
                        : loc.getProvider().replace("\"", "");
                body = String.format(Locale.US,
                        "{\"ok\":true,\"lat\":%.7f,\"lon\":%.7f,\"acc\":%.1f,"
                                + "\"provider\":\"%s\",\"age_s\":%d,\"fresh\":%s}",
                        loc.getLatitude(), loc.getLongitude(), loc.getAccuracy(),
                        provider, ageMs / 1000L, r.fresh ? "true" : "false");
            }
            respond(client, 200, body);
        } catch (Throwable ignored) {
            try {
                respond(client, 500, "{\"ok\":false,\"error\":\"error\"}");
            } catch (Throwable ignored2) {
            }
        }
    }

    private void respond(Socket client, int code, String body) throws Exception {
        byte[] data = body.getBytes(StandardCharsets.UTF_8);
        String status = code == 200 ? "OK" : "ERROR";
        String head = "HTTP/1.1 " + code + " " + status + "\r\n"
                + "Content-Type: application/json; charset=utf-8\r\n"
                + "Content-Length: " + data.length + "\r\n"
                + "Cache-Control: no-store\r\n"
                + "Connection: close\r\n\r\n";
        OutputStream out = client.getOutputStream();
        out.write(head.getBytes(StandardCharsets.US_ASCII));
        out.write(data);
        out.flush();
        try {
            client.shutdownOutput();
        } catch (Throwable ignored) {
        }
    }

    private static void closeQuietly(Socket client) {
        try {
            client.close();
        } catch (Throwable ignored) {
        }
    }

    @Override
    public void onDestroy() {
        active = false;
        running = false;
        if (server != null) {
            try {
                server.close();
            } catch (Throwable ignored) {
            }
            server = null;
        }
        if (serverThread != null) {
            serverThread.interrupt();
            serverThread = null;
        }
        if (clients != null) {
            clients.shutdownNow();
            clients = null;
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
