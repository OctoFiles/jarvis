package de.octofiles.jarvis.location;

import android.Manifest;
import android.app.Activity;
import android.app.NotificationManager;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

/** Einfache Oberflaeche: Standort-App aktivieren oder stoppen. */
public class MainActivity extends Activity {

    private static final int REQ = 42;
    private TextView status;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        float density = getResources().getDisplayMetrics().density;
        int pad = (int) (24 * density);

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("Jarvis Standort");
        title.setTextSize(26);
        box.addView(title);

        TextView info = new TextView(this);
        info.setText("Jarvis fragt deinen Standort nur, wenn du ihn danach fragst.\n\n"
                + "Kein Verlauf, kein Dauer-Tracking. Die App sendet nichts nach außen "
                + "und antwortet nur im lokalen Netz (WLAN), geschuetzt durch einen "
                + "Token, an deinen PC. Nach einem Neustart des Handys bitte hier "
                + "wieder starten.\n\n"
                + "Solange sie aktiv ist, laeuft eine Benachrichtigung (wenn "
                + "Benachrichtigungen erlaubt sind). Du kannst sie dort oder hier stoppen.");
        info.setTextSize(16);
        info.setPadding(0, pad / 2, 0, pad / 2);
        box.addView(info);

        status = new TextView(this);
        status.setTextSize(16);
        status.setPadding(0, pad / 2, 0, pad);
        box.addView(status);

        Button start = new Button(this);
        start.setText("Standort freigeben & starten");
        start.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                startFlow();
            }
        });
        box.addView(start);

        Button stop = new Button(this);
        stop.setText("Stoppen");
        stop.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                stopService(new Intent(MainActivity.this, LocationService.class));
                status.setText("Status: aus.");
                new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {
                    @Override
                    public void run() {
                        updateStatus();
                    }
                }, 400);
            }
        });
        box.addView(stop);

        setContentView(box);
        updateStatus();
    }

    private boolean hasLocationPermission() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                == PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION)
                == PackageManager.PERMISSION_GRANTED;
    }

    private void startFlow() {
        if (!hasLocationPermission()) {
            requestPermissions(new String[]{
                    Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION,
                    Manifest.permission.POST_NOTIFICATIONS
            }, REQ);
            return;
        }
        try {
            startForegroundService(new Intent(this, LocationService.class));
            status.setText("Status: startet ...");
            Toast.makeText(this, "Jarvis Standort ist aktiv.", Toast.LENGTH_SHORT).show();
            final NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null && !nm.areNotificationsEnabled()) {
                Toast.makeText(this,
                        "Hinweis: Benachrichtigungen sind aus; der Dienst laeuft trotzdem.",
                        Toast.LENGTH_LONG).show();
            }
            new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {
                @Override
                public void run() {
                    updateStatus();
                }
            }, 700);
        } catch (Throwable t) {
            status.setText("Status: Start fehlgeschlagen. Bitte erneut versuchen.");
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ) {
            if (hasLocationPermission()) {
                startFlow();
            } else {
                Toast.makeText(this,
                        "Ohne Standort-Berechtigung kann Jarvis deinen Standort nicht holen.",
                        Toast.LENGTH_LONG).show();
                updateStatus();
            }
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (status != null) {
            updateStatus();
        }
    }

    private void updateStatus() {
        if (LocationService.isRunning()) {
            String text = "Status: aktiv - Jarvis kann deinen Standort auf Anfrage abrufen.";
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null && !nm.areNotificationsEnabled()) {
                text += "\nHinweis: Benachrichtigungen sind aus; der Dienst laeuft "
                        + "trotzdem. Bitte in den Android-Einstellungen erlauben.";
            }
            status.setText(text);
        } else {
            status.setText("Status: aus. Tippe auf 'Standort freigeben & starten'.");
        }
    }
}
