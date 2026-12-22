"""Proaktiver System-Guardian.

Ueberwacht im Hintergrund VPN/Kill-Switch, Akkustand, Internet-Verbindung
und auf Wunsch die Ressourcen (RAM, CPU-/GPU-Temperatur). Gemeldet wird ueber
Signale, die im Hauptfenster zu Sprachwarnungen verbunden werden.
"""
from __future__ import annotations

import socket
import time
from typing import Iterable, Optional

import psutil
from PySide6.QtCore import QObject, QThread, Signal

from jarvis.utils.logger import log

# Bekannte VPN-Adapter-Namen (an dein VPN anpassen)
# Linux: wg0/tun0, Windows: WireGuard/TAP/Wintun.
VPN_ADAPTERS = ("tailscale", "wireguard", "tap-windows", "openvpn", "nordlynx",
                "wintun", "wg", "tun")


class ResourceWatch:
    """Reine Logik des Ressourcen-Waechters - ohne Thread, ohne Qt.

    ``check()`` bekommt Messwerte und liefert die Warnungen, die JETZT
    gesprochen werden sollen. Zwei Regeln verhindern Dauerfeuer:

    * Hysterese: erst wenn der Wert wieder deutlich unter die Grenze faellt
      (Grenze - ``margin``), gilt die Warnung als erledigt. Ein Wert, der um
      die Grenze pendelt, warnt also nicht bei jedem Messen erneut.
    * Cooldown: bleibt der Wert oben, wird fruehestens nach ``cooldown``
      Sekunden noch einmal gewarnt. 30 Minuten sind Absicht: Rechner, auf
      denen LM Studio und Chrome laufen, stehen oft dauerhaft bei 90 %+ RAM -
      alle 5 Minuten eine Ansage waere nur Laerm.
    """

    def __init__(
        self,
        ram_percent: int = 95,
        gpu_temp: int = 83,
        cpu_temp: int = 90,
        cooldown: float = 1800.0,
        margin: int = 3,
    ) -> None:
        self.ram_percent = int(ram_percent)
        self.gpu_temp = int(gpu_temp)
        self.cpu_temp = int(cpu_temp)
        self.cooldown = float(cooldown)
        self.margin = int(margin)
        self._above: dict[str, bool] = {}
        self._last: dict[str, float] = {}

    def _one(
        self, kind: str, value: Optional[float], limit: int, now: float, text: str
    ) -> list[str]:
        if value is None:
            return []
        if value < limit:
            if value < limit - self.margin:
                self._above[kind] = False
            return []
        if self._above.get(kind) and now - self._last.get(kind, -1e9) < self.cooldown:
            return []
        self._above[kind] = True
        self._last[kind] = now
        return [text.format(v=int(round(value)))]

    def check(
        self,
        now: float,
        ram_percent: Optional[float] = None,
        gpu_temps: Iterable[Optional[float]] = (),
        cpu_temp: Optional[float] = None,
    ) -> list[str]:
        warnings: list[str] = []
        warnings += self._one(
            "ram", ram_percent, self.ram_percent, now,
            "Warnung: Arbeitsspeicher bei {v} Prozent. "
            "Ich wuerde ein paar Programme schliessen.",
        )
        temps = [t for t in gpu_temps if t is not None]
        if temps:
            warnings += self._one(
                "gpu", max(temps), self.gpu_temp, now,
                "Warnung: Grafikkarte {v} Grad heiss.",
            )
        warnings += self._one(
            "cpu", cpu_temp, self.cpu_temp, now,
            "Warnung: Prozessor {v} Grad heiss.",
        )
        return warnings


class SystemGuardian(QThread):
    vpn_dropped = Signal(str)
    battery_low = Signal(int)
    connection_lost = Signal()
    resource_warning = Signal(str)

    def __init__(
        self,
        battery_threshold: int = 20,
        resource_watch: Optional[ResourceWatch] = None,
        resource_interval: int = 60,
    ) -> None:
        super().__init__()
        self._bat = battery_threshold
        self._watch = resource_watch
        self._interval = max(5, int(resource_interval))

    def _vpn_ok(self) -> bool:
        try:
            addrs = psutil.net_if_addrs()
            stats = psutil.net_if_stats()
        except Exception:
            return False
        for name in addrs:
            if any(v in name.lower() for v in VPN_ADAPTERS):
                st = stats.get(name)
                if st is not None and not st.isup:
                    continue
                if any(a.address for a in addrs[name]):
                    return True
        return False

    def _online(self) -> bool:
        try:
            with socket.create_connection(("1.1.1.1", 53), timeout=2):
                return True
        except OSError:
            return False

    def _read_metrics(self) -> tuple:
        """Aktuelle Werte holen. Jeder Fehler bedeutet 'kein Wert'."""
        try:
            ram = psutil.virtual_memory().percent
        except Exception:
            ram = None
        gpu_temps: list[Optional[float]] = []
        cpu_temp: Optional[float] = None
        try:
            from jarvis.tools import hardware
            gpu_temps = [g.temp_c for g in hardware.gpus()]
            cpu_temp = hardware.cpu_temperature()
        except Exception:
            pass
        return ram, gpu_temps, cpu_temp

    def _resource_round(self, now: float) -> None:
        """Eine Messrunde; sendet die faelligen Warnungen."""
        if self._watch is None:
            return
        ram, gpu_temps, cpu_temp = self._read_metrics()
        for msg in self._watch.check(now, ram, gpu_temps, cpu_temp):
            log.info("Ressourcen-Warnung: %s", msg)
            self.resource_warning.emit(msg)

    def run(self) -> None:
        try:
            had_vpn = self._vpn_ok()
        except Exception:
            had_vpn = False
        online = True
        bat_warned = False
        # Erste Messung sofort, danach im eingestellten Abstand.
        next_watch = 0.0
        while not self.isInterruptionRequested():
            try:
                ok = self._vpn_ok()
                if had_vpn and not ok:
                    self.vpn_dropped.emit("VPN-Verbindung abgebrochen! Kill-Switch aktiv.")
                had_vpn = ok

                now = self._online()
                if online and not now:
                    self.connection_lost.emit()
                online = now

                bat = psutil.sensors_battery()
                if bat is not None:
                    low = (not bat.power_plugged) and bat.percent <= self._bat
                    if low and not bat_warned:
                        bat_warned = True
                        self.battery_low.emit(int(bat.percent))
                    elif not low and bat_warned:
                        bat_warned = False

                stamp = time.monotonic()
                if stamp >= next_watch:
                    next_watch = stamp + self._interval
                    self._resource_round(stamp)
            except Exception:
                log.exception("System-Guardian: Runde fehlgeschlagen")
            # In kleinen Schritten schlafen, damit requestInterruption()
            # schnell wirkt. Ein msleep(5000) ignoriert die Unterbrechung und
            # erzwingt den wait()-Timeout beim Stoppen.
            for _ in range(50):
                if self.isInterruptionRequested():
                    break
                self.msleep(100)


class _GuardianBridge(QObject):
    vpn_dropped = Signal(str)
    battery_low = Signal(int)
    connection_lost = Signal()
    resource_warning = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        try:
            from PySide6.QtCore import QCoreApplication
            app = QCoreApplication.instance()
            if app is not None and self.thread() is not app.thread():
                self.moveToThread(app.thread())
        except Exception:
            pass


_bridge = _GuardianBridge()
_guardian: Optional[SystemGuardian] = None


def _stop_guardian_thread(guard: SystemGuardian) -> None:
    try:
        guard.requestInterruption()
        guard.quit()
        if not guard.wait(6000):
            # KEIN terminate(): QThread::terminate() ist nicht thread-safe und
            # kann mitten in der laufenden Python-Schleife den Interpreter
            # inkonsistent hinterlassen. Der Thread darf im schlimmsten Fall
            # noch einmal zyklusweise weiterlaufen; das ist harmlos, weil
            # isInterruptionRequested() gesetzt ist und die Schleife endet.
            log.warning(
                "System-Guardian-Thread stoppte nicht innerhalb von 6 s "
                "- laeuft ggf. noch bis zum naechsten Zyklus weiter."
            )
    except RuntimeError:
        pass


def start_guardian(
    battery_threshold: int = 20,
    resource_watch: Optional[ResourceWatch] = None,
    resource_interval: int = 60,
) -> tuple:
    global _guardian
    if _guardian is not None and _guardian.isRunning():
        return (True, "System-Guardian laeuft bereits.")
    if _guardian is not None:
        _stop_guardian_thread(_guardian)
    guard = SystemGuardian(battery_threshold, resource_watch, resource_interval)
    guard.vpn_dropped.connect(_bridge.vpn_dropped)
    guard.battery_low.connect(_bridge.battery_low)
    guard.connection_lost.connect(_bridge.connection_lost)
    guard.resource_warning.connect(_bridge.resource_warning)
    _guardian = guard
    guard.start()
    return (True, "System-Guardian aktiv.")


def stop_guardian() -> tuple:
    global _guardian
    if _guardian:
        _stop_guardian_thread(_guardian)
        _guardian = None
        return (True, "System-Guardian gestoppt.")
    return (True, "System-Guardian war nicht aktiv.")


def get_guardian() -> Optional[_GuardianBridge]:
    """Gibt die laufende Guardian-Instanz zurueck (fuer Signal-Verdrahtung)."""
    return _bridge
