"""Regressionstest fuer die Leerlauf-Drosselung des Plasmakerns.

Der Kern war mit Abstand der groesste CPU-Verbraucher im Leerlauf:

  * Er zeichnete halbtransparent. Qt musste dadurch bei jedem Frame das
    komplette Fenster (Buehne, Denkprozess, Beschriftungen) neu zeichnen.
  * Er lief mit 30 fps, obwohl sich im Leerlauf nur langsam etwas bewegt.

Der Test sichert die drei Gegenmassnahmen ab:

  1. Der Kern zeichnet undurchsichtig (WA_OpaquePaintEvent) und malt den
     Buehnenhintergrund selbst - pixelgleich zum Original.
  2. Die Bildrate haengt am Zustand: 0 fps ohne Animation, 10 fps mit
     Fokus, 2 fps im Hintergrund, 30 fps nur bei aktiven Zustaenden.
  3. Der Hintergrund-Blitt trifft die Buehne exakt (kein sichtbarer Kasten).
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
os.environ.setdefault("JARVIS_ROOT", os.path.join(
    os.environ.get("TEMP", "."), "jarvis_plasma_throttle_test"))

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from jarvis.gui.plasma.core import PlasmaCore  # noqa: E402
from jarvis.gui.plasma.stage import JarvisStage  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv[:1])


class _FakeWindow:
    def __init__(self, active: bool) -> None:
        self._active = active

    def isActiveWindow(self) -> bool:  # noqa: N802 - Qt-Namensschema
        return self._active


# ---- 1. Undurchsichtig zeichnen -----------------------------------------
core = PlasmaCore()
assert core.testAttribute(Qt.WA_OpaquePaintEvent), \
    "Kern muss undurchsichtig zeichnen, sonst repaintet Qt das ganze Fenster"
assert not core.testAttribute(Qt.WA_TranslucentBackground), \
    "WA_TranslucentBackground darf nicht gesetzt sein"

# ---- 2. Bildrate je Zustand ---------------------------------------------
core._idle_animation = True
for active, expected in ((True, 100), (False, 500)):
    core.window = lambda a=active: _FakeWindow(a)  # type: ignore[method-assign]
    assert core._interval() == expected, \
        f"Leerlauf mit aktiv={active}: {core._interval()} statt {expected} ms"

core._idle_animation = False
assert core._interval() == 0, "Ohne Leerlauf-Animation muss der Timer stehen"

core._idle_animation = True
core.set_state("thinking")
assert core._interval() <= 50, "Aktive Zustaende muessen animiert bleiben"

core.set_state("idle")
core._timer.stop()

# ---- 3. Hintergrund-Blitt trifft die Buehne -----------------------------
stage = JarvisStage()
stage.resize(900, 700)
stage.show()
app.processEvents()
stage.core.update()
app.processEvents()

with_core = stage.grab().toImage()
stage.core.hide()
app.processEvents()
without_core = stage.grab().toImage()

# Die Ecken des Kern-Rechtecks liegen ausserhalb des Plasmas: dort muss der
# Kern exakt zeigen, was sonst die Buehne (und ihre Kinder) zeigt. Sonst
# waere ein dunkler Kasten um die Kugel sichtbar.
rect = stage.core.geometry()
corners = (
    (rect.x() + 6, rect.y() + 6),
    (rect.right() - 6, rect.y() + 6),
    (rect.x() + 6, rect.bottom() - 6),
    (rect.right() - 6, rect.bottom() - 6),
)
for x, y in corners:
    assert with_core.pixelColor(x, y) == without_core.pixelColor(x, y), (
        "Kern-Hintergrund weicht bei "
        f"({x},{y}) ab: {with_core.pixelColor(x, y).name()} != "
        f"{without_core.pixelColor(x, y).name()}"
    )

# Und in der Mitte muss der Kern natuerlich sichtbar sein.
cx, cy = rect.center().x(), rect.center().y()
assert with_core.pixelColor(cx, cy) != without_core.pixelColor(cx, cy), \
    "Kern zeichnet nichts"

stage.hide()
print("PLASMA IDLE THROTTLE TESTS OK")
