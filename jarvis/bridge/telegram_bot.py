"""Telegram-Bridge fuer Jarvis.

Ermoeglicht es, Jarvis vom Handy/PC ueber Telegram zu steuern: Nachrichten
werden an denselben Agent geschickt wie die GUI-Eingabe (inklusive Busy-
Queue), Antworten laufen zurueck in den Telegram-Chat. Riskante Aktionen
werden ueber ein Inline-Keyboard (Ja/Nein) bestaetigt.

Voraussetzungen (config.json):
  "telegram_bot_token": "123456:ABC...",     # von @BotFather
  "telegram_enabled": true,
  "telegram_allowed_user_ids": "123456"       # leer = jeder
"""
from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import threading
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from jarvis.utils.logger import log

CONFIRM_YES = "conf_yes"
CONFIRM_NO = "conf_no"


def _log_send_failure(fut) -> None:
    try:
        exc = fut.exception()
    except Exception:
        return
    if exc is not None:
        log.warning("Telegram-Nachricht fehlgeschlagen: %s", exc)


class TelegramBridge:
    """Kapselt den Telegram-Bot und verbindet ihn mit dem Jarvis-Agenten."""

    def __init__(self, settings, window) -> None:
        self.settings = settings
        self.window = window
        self.agent = window.agent
        self.token = (settings.telegram_bot_token or "").strip()
        self._allowed = self._parse_allowed(settings.telegram_allowed_user_ids or "")
        self._app = None
        self._loop = None
        self._thread = None
        self._started = False
        self._signals_connected = False
        self._last_chat_id: Optional[int] = None
        self._last_sender_id: Optional[int] = None
        self._chat_queue: deque = deque()
        self._chat_lock = threading.Lock()
        self._pending_confirm = None  # (threading.Event, dict, int chat_id)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._started:
            return
        if self._thread is not None and self._thread.is_alive():
            log.warning("Telegram-Bridge laeuft noch - Neustart uebersprungen")
            return
        self._started = True
        self.agent.add_confirmation_provider(self._confirmation_provider)
        # Signale: agent lebt im (Worker-)Thread der Signale -> Senden direkt
        # via Thread-safe-Loop. Queued um GUI-Thread-Sicherheit zu vermeiden.
        self._connect_signals()
        self._thread = threading.Thread(target=self._run, daemon=True, name="telegram-bot")
        self._thread.start()
        log.info("Telegram-Bridge gestartet (Allowed: %s)", self._allowed or "jeder")

    def _connect_signals(self) -> None:
        if self._signals_connected:
            return
        self._signals_connected = True
        self.agent.reply_ready.connect(self._on_reply_ready, Qt.DirectConnection)
        self.agent.error_occurred.connect(self._on_error, Qt.DirectConnection)

    def _disconnect_signals(self) -> None:
        if not self._signals_connected:
            return
        self._signals_connected = False
        for signal, slot in ((self.agent.reply_ready, self._on_reply_ready),
                             (self.agent.error_occurred, self._on_error)):
            try:
                signal.disconnect(slot)
            except Exception as exc:
                log.warning("Telegram-Signal konnte nicht getrennt werden: %s", exc)

    def _remove_confirmation_provider(self) -> None:
        providers = getattr(self.agent, "confirmation_provider", None)
        if providers is None:
            return
        if isinstance(providers, (list, tuple)):
            rest = [p for p in providers if p != self._confirmation_provider]
            self.agent.confirmation_provider = rest or None
        elif providers == self._confirmation_provider:
            self.agent.confirmation_provider = None

    def shutdown(self) -> None:
        self._started = False
        self._disconnect_signals()
        self._remove_confirmation_provider()
        app, loop = self._app, self._loop
        if app is not None and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(app.stop_running)
            except RuntimeError as exc:
                log.warning("Telegram-Bridge konnte nicht beendet werden: %s", exc)

    # ------------------------------------------------------------------
    # Bot-Eventloop (eigener Thread)
    # ------------------------------------------------------------------
    def _run(self) -> None:
        try:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            app = Application.builder().token(self.token).build()
            self._app = app
            app.add_handler(CommandHandler("start", self._cmd_start))
            app.add_handler(CommandHandler("help", self._cmd_help))
            app.add_handler(CommandHandler("status", self._cmd_status))
            app.add_handler(CommandHandler("presets", self._cmd_presets))
            app.add_handler(CommandHandler("last", self._cmd_last))
            app.add_handler(CommandHandler("clip", self._cmd_clip))
            app.add_handler(CallbackQueryHandler(self._on_callback))
            app.add_handler(
                MessageHandler(filters.TEXT, self._on_text)
            )
            app.add_handler(
                MessageHandler(filters.PHOTO, self._on_photo)
            )
            app.run_polling(allowed_updates=None, drop_pending_updates=True)
        except Exception as exc:
            log.exception("Telegram-Bot fehlgeschlagen: %s", exc)
            self._started = False
            self._disconnect_signals()
            self._remove_confirmation_provider()

    # ------------------------------------------------------------------
    # Berechtigungen
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_allowed(raw: str) -> List[int]:
        ids = []
        for part in (raw or "").split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                ids.append(int(part))
        return ids

    def _is_allowed(self, chat_id) -> bool:
        if not self._allowed:
            return True
        try:
            return int(chat_id) in self._allowed
        except (TypeError, ValueError):
            return False

    def _authorize(self, update) -> Optional[Tuple[int, int]]:
        user = getattr(update, "effective_user", None)
        chat = getattr(update, "effective_chat", None)
        sender_id = getattr(user, "id", None)
        chat_id = getattr(chat, "id", None)
        if sender_id is not None:
            allowed = self._is_allowed(sender_id)
        elif chat_id is not None:
            allowed = self._is_allowed(chat_id)
        else:
            allowed = not self._allowed
        if not allowed:
            return None
        return (int(chat_id) if chat_id is not None else int(sender_id),
                int(sender_id) if sender_id is not None else int(chat_id))

    def _remember(self, ids: Tuple[int, int]) -> None:
        self._last_chat_id, self._last_sender_id = ids

    def _queue_chat(self, ids: Tuple[int, int]) -> None:
        with self._chat_lock:
            while len(self._chat_queue) >= 8:
                self._chat_queue.popleft()
            self._chat_queue.append(ids)

    def _take_chat(self) -> Optional[Tuple[int, int]]:
        with self._chat_lock:
            if self._chat_queue:
                return self._chat_queue.popleft()
        if getattr(self.agent, "_current_source", "") == "telegram":
            if self._last_chat_id is not None:
                return self._last_chat_id, self._last_sender_id
        return None

    # ------------------------------------------------------------------
    # Ausgehende Nachrichten (Thread-sicher)
    # ------------------------------------------------------------------
    def _send(self, chat_id, text: str, reply_markup=None, sender_id=None) -> None:
        if self._loop is None or self._loop.is_closed() or self._app is None or not (chat_id or ""):
            return
        if not self._is_allowed(sender_id if sender_id is not None else chat_id):
            return
        coro = self._app.bot.send_message(
            chat_id=chat_id,
            text=(text or "")[:4000],
            reply_markup=reply_markup,
        )
        try:
            fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        except Exception:
            log.exception("Telegram-Nachricht konnte nicht gesendet werden")
            return
        fut.add_done_callback(_log_send_failure)

    def _on_reply_ready(self, text: str) -> None:
        if getattr(self.agent, "_current_source", "") != "telegram":
            return
        target = self._take_chat()
        if target is None:
            return
        text = (text or "").strip()
        if not text:
            return
        self._send(target[0], text, sender_id=target[1])

    def _on_error(self, message: str) -> None:
        if getattr(self.agent, "_current_source", "") != "telegram":
            return
        target = self._take_chat()
        if target is None:
            return
        self._send(target[0], f"Fehler: {message}", sender_id=target[1])

    # ------------------------------------------------------------------
    # Bestaetigungen (riskante Aktionen) via Telegram
    # ------------------------------------------------------------------
    def _confirmation_provider(self, tool_name: str, message: str, args) -> Optional[bool]:
        """Wird vom Agenten synchron aufgerufen. Liefert True/False aus der
        Telegram-Antwort oder None, wenn nicht fuer Telegram bestimmt."""
        if getattr(self.agent, "_current_source", "gui") != "telegram":
            return None  # GUI-Anfrage -> GUI-Dialog behalten
        with self._chat_lock:
            target = self._chat_queue[0] if self._chat_queue else None
        if target is None and self._last_chat_id is not None:
            target = (self._last_chat_id, self._last_sender_id)
        if target is None:
            return False
        chat_id, sender_id = target
        if not self._is_allowed(sender_id if sender_id is not None else chat_id):
            return False
        evt = threading.Event()
        result: Dict[str, Any] = {}
        self._pending_confirm = (evt, result, chat_id)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Ja", callback_data=CONFIRM_YES),
                                    InlineKeyboardButton("Nein", callback_data=CONFIRM_NO)]])
        self._send(chat_id, f"Jarvis moechte:\n\n{message}\n\nAusfuehren?", kb)
        timeout = int(getattr(self.settings, "confirm_timeout", 300))
        evt.wait(timeout=timeout)
        self._pending_confirm = None
        return bool(result.get("val", False))

    async def _on_callback(self, update, context) -> None:
        query = update.callback_query
        data = query.data
        if data in (CONFIRM_YES, CONFIRM_NO):
            pending = self._pending_confirm
            if pending is None:
                await query.answer("Keine offene Bestaetigung.")
                return
            evt, result, chat_id = pending
            target_chat = getattr(query.message, "chat_id", None)
            user_id = getattr(update.effective_user, "id", None)
            if user_id is not None:
                authorized = self._is_allowed(user_id)
            else:
                authorized = target_chat is not None and self._is_allowed(target_chat)
            if not authorized or target_chat is None or int(target_chat) != int(chat_id):
                await query.answer("Nicht autorisiert.", show_alert=True)
                return
            await query.answer()
            result["val"] = data == CONFIRM_YES
            evt.set()
            label = "ausgefuehrt" if data == CONFIRM_YES else "abgelehnt"
            await query.edit_message_text(f"Bestaetigung: {label}.")
            return
        await query.answer("Unbekannte Aktion.")

    # ------------------------------------------------------------------
    # Befehle
    # ------------------------------------------------------------------
    async def _cmd_start(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        await update.message.reply_text(
            "Hallo! Du steuerst Jarvis jetzt ueber Telegram.\n"
            "Einfach eine Nachricht schreiben, z.B. 'Oeffne Spotify'.\n"
            "/help zeigt die Befehle."
        )

    async def _cmd_help(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        await update.message.reply_text(
            "/status - Jarvis-Status\n"
            "/presets - Presets anzeigen\n"
            "/last - letzte Chat-Eintraege\n"
            "/clip - letzten Bildschirm-Clip speichern\n"
            "/start - neu verbinden\n\n"
            "Tipp: Bild senden = Jarvis analysiert es."
        )

    async def _cmd_status(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        busy = "beschaeftigt" if self.agent.is_busy else "bereit"
        model = getattr(self.settings, "model_name", "?") or "?"
        await update.message.reply_text(
            f"Jarvis ist {busy}.\nModell: {model}"
        )

    async def _cmd_presets(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        try:
            from jarvis.tools.presets import preset_names
            names = preset_names()
            await update.message.reply_text(
                "Presets: " + (", ".join(sorted(names)) or "-")
            )
        except Exception:
            log.exception("Presets konnten nicht geladen werden")
            await update.message.reply_text("Keine Presets gefunden.")

    async def _cmd_last(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        lines = self._read_chat_log()
        await update.message.reply_text(lines or "Noch keine Eintraege heute.")

    async def _cmd_clip(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        await update.message.reply_text("Clip wird gespeichert ...")
        self._queue_chat(ids)
        self.agent.submit("clip that", source="telegram", origin="telegram")

    # ------------------------------------------------------------------
    # Nachrichten
    # ------------------------------------------------------------------
    async def _on_text(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        text = (update.message.text or "").strip()
        if not text:
            return
        self._log_to_gui(text)
        self._queue_chat(ids)
        self.agent.submit(text, source="telegram", origin="telegram")

    async def _on_photo(self, update, context) -> None:
        ids = self._authorize(update)
        if ids is None:
            return
        self._remember(ids)
        caption = (update.message.caption or "").strip() or "Was ist auf diesem Bild zu sehen?"
        photo = update.message.photo[-1]
        path = None
        try:
            file = await photo.get_file()
            ext = os.path.splitext(file.file_path or "")[1] or ".jpg"
            fd, path = tempfile.mkstemp(suffix=ext, prefix="jarvis_tg_")
            os.close(fd)
            await file.download_to_drive(path)
        except Exception as exc:
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass
            await update.message.reply_text(f"Bild konnte nicht geladen werden: {exc}")
            return
        self._log_to_gui(f"[Foto] {caption}")
        try:
            result = await asyncio.to_thread(self._analyze_image, path, caption)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        await update.message.reply_text((result or "(Keine Antwort.)")[:4000])

    def _analyze_image(self, path: str, prompt: str) -> str:
        try:
            with open(path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("ascii")
            data_url = f"data:image/jpeg;base64,{b64}"
            return self.window.client.chat_vision(data_url, prompt)
        except Exception as exc:
            log.exception("Telegram-Vision fehlgeschlagen")
            return f"Bildanalyse fehlgeschlagen: {exc}"

    # ------------------------------------------------------------------
    # Hilfsfunktionen
    # ------------------------------------------------------------------
    def _log_to_gui(self, text: str) -> None:
        from jarvis.utils.qt_bridge import run_on_gui_thread
        run_on_gui_thread(lambda: self.window.chat.add_system_message(
            f"[Telegram] {text}", error=False
        ))

    def _read_chat_log(self) -> str:
        try:
            from jarvis.config.settings import data_dir
            import datetime
            date_str = datetime.date.today().isoformat()
            path = os.path.join(data_dir(), "chat_verlauf", f"{date_str}.txt")
            if not os.path.isfile(path):
                return ""
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
            return "\n".join(lines[-15:]) or ""
        except Exception:
            log.exception("Chat-Verlauf konnte nicht gelesen werden")
            return ""