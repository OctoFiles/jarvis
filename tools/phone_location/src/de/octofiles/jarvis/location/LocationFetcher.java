package de.octofiles.jarvis.location;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationManager;
import android.os.CancellationSignal;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

/** Holt einen moeglichst frischen Standort (Fused/GPS/Netz parallel, 12 s). */
final class LocationFetcher {

    static final long FRESH_TIMEOUT_MS = 12000L;
    static final long MAX_FALLBACK_AGE_MS = 3600L * 1000L;

    static final class Result {
        final Location location;
        final boolean fresh;
        final String error;

        Result(Location location, boolean fresh, String error) {
            this.location = location;
            this.fresh = fresh;
            this.error = error;
        }
    }

    private LocationFetcher() {
    }

    static Result fetch(Context ctx, boolean checkPermissions) {
        try {
            if (checkPermissions) {
                boolean fine = ctx.checkSelfPermission(
                        Manifest.permission.ACCESS_FINE_LOCATION)
                        == PackageManager.PERMISSION_GRANTED;
                boolean coarse = ctx.checkSelfPermission(
                        Manifest.permission.ACCESS_COARSE_LOCATION)
                        == PackageManager.PERMISSION_GRANTED;
                if (!fine && !coarse) {
                    return new Result(null, false, "permission_denied");
                }
            }
            LocationManager lm =
                    (LocationManager) ctx.getSystemService(Context.LOCATION_SERVICE);
            if (lm == null) {
                return new Result(null, false, "no_location_service");
            }
            if (!lm.isLocationEnabled()) {
                return new Result(null, false, "location_disabled");
            }
            Location last = bestLastKnown(lm);
            Location fresh = fetchFreshAny(lm);
            if (fresh != null) {
                return new Result(fresh, true, null);
            }
            if (last != null) {
                long ageMs = Math.max(0L, System.currentTimeMillis() - last.getTime());
                if (ageMs <= MAX_FALLBACK_AGE_MS) {
                    return new Result(last, false, null);
                }
                return new Result(null, false, "too_old");
            }
            return new Result(null, false, "no_fix");
        } catch (SecurityException se) {
            return new Result(null, false, "permission_denied");
        } catch (Throwable t) {
            return new Result(null, false, "error");
        }
    }

    /** Startet Fused/GPS/Netz gleichzeitig und nimmt den ersten brauchbaren Fix. */
    private static Location fetchFreshAny(final LocationManager lm) {
        final CompletableFuture<Location> first = new CompletableFuture<>();
        final List<CancellationSignal> cancels = new ArrayList<>();
        final ExecutorService callbackPool = Executors.newFixedThreadPool(3);
        final String[] providers = new String[]{
                "fused", LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER
        };
        boolean anyStarted = false;
        for (String provider : providers) {
            try {
                if (!isProviderOn(lm, provider)) {
                    continue;
                }
                final CancellationSignal cancel = new CancellationSignal();
                cancels.add(cancel);
                anyStarted = true;
                lm.getCurrentLocation(provider, cancel, callbackPool,
                        new Consumer<Location>() {
                            @Override
                            public void accept(Location location) {
                                if (location != null) {
                                    first.complete(location);
                                }
                            }
                        });
            } catch (SecurityException se) {
                callbackPool.shutdownNow();
                throw se;
            } catch (Throwable ignored) {
                // Provider nicht vorhanden -> naechsten testen.
            }
        }
        if (!anyStarted) {
            callbackPool.shutdownNow();
            return null;
        }
        try {
            return first.get(FRESH_TIMEOUT_MS, TimeUnit.MILLISECONDS);
        } catch (Throwable ignored) {
            return null;
        } finally {
            for (CancellationSignal cancel : cancels) {
                try {
                    cancel.cancel();
                } catch (Throwable ignored) {
                }
            }
            callbackPool.shutdownNow();
        }
    }

    private static Location bestLastKnown(LocationManager lm) {
        Location best = null;
        String[] providers = new String[]{
                "fused", LocationManager.GPS_PROVIDER,
                LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER
        };
        for (String provider : providers) {
            try {
                Location loc = lm.getLastKnownLocation(provider);
                if (loc != null && (best == null || loc.getTime() > best.getTime())) {
                    best = loc;
                }
            } catch (SecurityException se) {
                throw se;
            } catch (Throwable ignored) {
            }
        }
        return best;
    }

    private static boolean isProviderOn(LocationManager lm, String provider) {
        try {
            return lm.isProviderEnabled(provider);
        } catch (Throwable t) {
            return false;
        }
    }
}
