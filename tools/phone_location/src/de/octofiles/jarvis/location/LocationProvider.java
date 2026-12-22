package de.octofiles.jarvis.location;

import android.Manifest;
import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.location.Location;
import android.net.Uri;
import android.os.Binder;
import android.os.Process;

import java.util.Locale;

/**
 * ADB-Weg (optional): Liefert den Standort nur an die ADB-Shell (UID 2000).
 * Fuer den WLAN-Weg fuellt LocationService denselben Standort als JSON aus.
 */
public class LocationProvider extends ContentProvider {

    public static final String AUTHORITY = "de.octofiles.jarvis.location";

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection,
                        String[] selectionArgs, String sortOrder) {
        int uid = Binder.getCallingUid();
        if (uid != Process.SHELL_UID && uid != Process.myUid()) {
            throw new SecurityException("only adb shell may query");
        }
        MatrixCursor cursor = new MatrixCursor(new String[]{
                "lat", "lon", "acc", "provider", "age_s", "fresh", "error"
        });
        try {
            Context ctx = getContext();
            if (ctx == null) {
                return one(cursor, "", "", "", "", "", "0", "no_context");
            }
            boolean fine = ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                    == PackageManager.PERMISSION_GRANTED;
            boolean coarse = ctx.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION)
                    == PackageManager.PERMISSION_GRANTED;
            if (!fine && !coarse) {
                return one(cursor, "", "", "", "", "", "0", "permission_denied");
            }
            LocationFetcher.Result r = LocationFetcher.fetch(ctx, false);
            if (r.error != null && !r.error.isEmpty()) {
                return one(cursor, "", "", "", "", "", "0", r.error);
            }
            Location loc = r.location;
            if (loc == null) {
                return one(cursor, "", "", "", "", "", "0", "error");
            }
            long ageMs = Math.max(0L, System.currentTimeMillis() - loc.getTime());
            return one(cursor,
                    num(loc.getLatitude()), num(loc.getLongitude()),
                    num(loc.getAccuracy()),
                    loc.getProvider() == null ? "" : loc.getProvider(),
                    String.valueOf(ageMs / 1000L),
                    r.fresh ? "1" : "0", "");
        } catch (SecurityException se) {
            return one(cursor, "", "", "", "", "", "0", "permission_denied");
        } catch (Throwable t) {
            return one(cursor, "", "", "", "", "", "0", "error");
        }
    }

    private static String num(double value) {
        if (Double.isNaN(value) || Double.isInfinite(value)) {
            return "";
        }
        return String.format(Locale.US, "%.7f", value);
    }

    private static Cursor one(MatrixCursor cursor, String lat, String lon,
                              String acc, String provider, String ageSec,
                              String fresh, String error) {
        cursor.addRow(new Object[]{lat, lon, acc, provider, ageSec, fresh, error});
        return cursor;
    }

    @Override
    public String getType(Uri uri) {
        return null;
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        throw new UnsupportedOperationException("read only");
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        throw new UnsupportedOperationException("read only");
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection,
                      String[] selectionArgs) {
        throw new UnsupportedOperationException("read only");
    }
}
