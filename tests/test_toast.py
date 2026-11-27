"""Job 6.1 - Toast-Benachrichtigungen (AP 6.1 / Toast-Mechanismus).

Laeuft als eigenstaendiges Skript (Projekt-Konvention, siehe tests/test_core.py):
  python tests/test_toast.py
"""
import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, ".")

from PySide6.QtCore import QObject, QEventLoop, QMetaObject, QThread, QTimer, Slot
from PySide6.QtWidgets import QApplication, QLabel, QWidget

app = QApplication(sys.argv)

from jarvis.config.settings import Settings
from jarvis.gui.toast import (
    ToastManager,
    MAX_VISIBLE_TOASTS,
    TEXT_MAX_LEN,
)
from jarvis.tools import system_tools
from jarvis.tools.registry import ToolRegistry, TIER_MODIFY


def _make_manager() -> ToastManager:
    manager = ToastManager()
    manager.set_container(QWidget())
    return manager


# ---------------------------------------------------------------------------
# 1) Toast anzeigen + schliessen
# ---------------------------------------------------------------------------
manager = _make_manager()
tid = manager.show("Warnung", "Arbeitsspeicher bei 95 Prozent.")
assert tid, "Toast-ID muss zurueckgegeben werden"
assert len(manager._toasts) == 1, "Toast muss im Manager erfasst sein"
assert manager.close(tid) is True, "Toast muss per ID schliessen koennen"
assert len(manager._toasts) == 0, "Toast-Liste muss nach Close leer sein"
manager.deleteLater()

manager = _make_manager()
assert manager.show("  ", "") == "", "Leere Inhalte muessen keinen Toast erzeugen"
assert len(manager._toasts) == 0
manager.deleteLater()

# ---------------------------------------------------------------------------
# 2) Content-Sanitisierung + Maximalaequenzen
# ---------------------------------------------------------------------------
manager = _make_manager()
long_text = "x" * 5000
assert manager.show("Titel", long_text) != ""
labels = manager._toasts[0]["widget"].findChildren(QLabel)
texts = [lab.text() for lab in labels]
assert all(len(t) <= TEXT_MAX_LEN for t in texts), [len(t) for t in texts]
manager.close(manager._toasts[0]["id"])
manager.deleteLater()

manager = _make_manager()
tid = manager.show("Ti\x00tle", "Text mit \x01 Steuerzeichen")
labels = manager._toasts[0]["widget"].findChildren(QLabel)
texts = [lab.text() for lab in labels]
assert all("\x00" not in t and "\x01" not in t for t in texts), texts
manager.close(tid)
manager.deleteLater()

# ---------------------------------------------------------------------------
# 3) Mehrfachbenachrichtigungen + Ueberlastungs-Verhalten
# ---------------------------------------------------------------------------
manager = _make_manager()
ids = [manager.show(f"T{i}", f"Text {i}") for i in range(MAX_VISIBLE_TOASTS)]
assert len(manager._toasts) == MAX_VISIBLE_TOASTS, "Mehrfachbenachrichtigung muss zaehlen"
first_id = ids[0]
new_id = manager.show("T4", "Text 4")
assert len(manager._toasts) == MAX_VISIBLE_TOASTS, "Ueberlastung muss aeltesten schliessen"
assert manager.close(first_id) is False, "Ueberlauf muss den aeltesten bereits geschlossen haben"
assert new_id != first_id, "Vierter Toast muss einen neuen ID bekommen"
manager.close_all()
manager.deleteLater()

# ---------------------------------------------------------------------------
# 4) Auto-Close ueber Timeout-Slot
# ---------------------------------------------------------------------------
manager = _make_manager()
tid = manager.show("T", "X")
manager._on_toast_timeout(tid)
assert len(manager._toasts) == 0, "Auto-Close ueber Timeout-Slot muss funktionieren"
manager.deleteLater()

# ---------------------------------------------------------------------------
# 5) Thread-Sicherheit: Signal-Emission aus Worker-Thread (queued delivery)
# ---------------------------------------------------------------------------
manager = _make_manager()
fired: list = []
manager_holder: dict = {"m": manager}

class _ToastEmitter(QObject):
    @Slot()
    def emitToast(self) -> None:
        fired.append(True)
        manager_holder["m"].toastRequested.emit("Warnung", "aus Worker-Thread")

class _ToastThread(QThread):
    def run(self) -> None:
        self.exec()

emitter = _ToastEmitter()
thread = _ToastThread()
emitter.moveToThread(thread)
thread.start()
QMetaObject.invokeMethod(emitter, "emitToast")
loop = QEventLoop()
QTimer.singleShot(800, loop.quit)
loop.exec()
thread.quit()
thread.wait()
assert fired, "Worker-Thread hat die Aktion nicht ausgefuehrt"
assert len(manager._toasts) == 1, "Cross-Thread-Signal wurde nicht zugestellt"
manager.close_all()
manager.deleteLater()

# ---------------------------------------------------------------------------
# 6) system_tools.notify: Notifier-Call, Sanitisierung, Validierung
# ---------------------------------------------------------------------------
calls = []
assert system_tools.set_toast_notifier(lambda t, x, app: calls.append((t, x, app))) is True
ok, msg = system_tools.notify("Warnung", "Arbeitsspeicher voll", "guardian")
assert ok is True, msg
assert calls and calls[-1][0] == "Warnung", calls
assert calls[-1][2] == "guardian", calls

calls.clear()
ok, msg = system_tools.notify("  Ti\x00tle  ", "z" * 500, "app1")
assert ok is True, msg
assert calls, "Notifier muss fuer gueltige Inhalte aufgerufen werden"
assert "\x00" not in calls[-1][0], calls[-1][0]
assert calls[-1][0].strip() == "Title", calls[-1][0]
assert len(calls[-1][1]) == 400, len(calls[-1][1])

ok, msg = system_tools.notify("   ", "", "app")
assert ok is False, "Leere Benachrichtigung muss abgelehnt werden"
assert "leer" in msg.lower(), msg

previous = system_tools._TOAST_NOTIFIER
system_tools._TOAST_NOTIFIER = None
ok, msg = system_tools.notify("T", "X", "app")
assert ok is True and "Kein Toast-Backend" in msg, (ok, msg)
system_tools._TOAST_NOTIFIER = previous

# ---------------------------------------------------------------------------
# 7) Registry: notify registriert, Tier 2, Validierung
# ---------------------------------------------------------------------------
registry = ToolRegistry(Settings())
notify_tool = registry.get("notify")
assert notify_tool is not None, "notify muss registriert sein (Job 6.1)"
assert notify_tool.tier == TIER_MODIFY, notify_tool.tier
ok, err = registry.validate("notify", {"title": "T", "text": "X", "app_id": "a"})
assert ok, err
ok, err = registry.validate("notify", {"title": "T"})
assert not ok, err

print("ALL TOAST TESTS OK - ToastManager, notify, Registry (Job 6.1)")
