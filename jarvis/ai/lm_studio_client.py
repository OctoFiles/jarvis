"""Client fuer OpenAI-kompatible Chat-Completions-APIs.

Funktioniert mit LM Studio (lokal, kein Key noetig) sowie mit
Cloud-Gateways wie OpenCode Zen oder OpenRouter (mit Bearer-API-Key).
"""
from __future__ import annotations

import json
import time
import threading
from typing import Callable, Dict, List, Optional, Tuple

from jarvis.utils.logger import log


class _LazyHttpx:
    """Liefert httpx erst beim ersten Zugriff.

    ``import httpx`` zieht httpcore, h2 und die SSL-Konfiguration nach und
    kostete beim Start gemessen mehrere hundert Millisekunden, obwohl beim
    reinen Fensterstart noch keine Anfrage laeuft. Alle bisherigen
    ``httpx.X``-Zugriffe funktionieren unveraendert; der Import passiert
    beim ersten echten Request.
    """

    def __getattr__(self, name):
        import httpx as _real

        return getattr(_real, name)


httpx = _LazyHttpx()

MSG_NOT_FOUND = "Modell-Dienst nicht gefunden. Starte Ollama oder LM Studio und lade ein Modell."


class LMStudioError(Exception):
    """Verstaendlicher Fehler bei der LLM-Kommunikation."""


class LMStudioRequestCancelled(Exception):
    """Der Nutzer hat die laufende Anfrage abgebrochen.

    Bewusst KEIN LMStudioError: der Aufrufer soll den Abbruch nicht als
    Fehler anzeigen, sondern schweigend die Runde beenden.
    """


class _EmptyResponse(LMStudioError):
    """Das Modell hat gestreamt, aber keinen sichtbaren Text geliefert.

    Passiert bei stark ausgelasteten Gateways sporadisch (Stream endet ohne
    ein einziges Inhalts-Delta). Statt die Runde mit einer Fehlermeldung
    abzubrechen, probiert _run_stream das naechste Modell.
    """


class _StreamRetry(Exception):
    """Interner Marker: die Streaming-Antwort kam mit einem HTTP-Fehler.

    Traegt die Response mit, damit der Aufrufer wie bei _run() entscheiden
    kann (Tageslimit -> naechstes Modell, 5xx -> Retry, ...).
    """

    def __init__(self, response) -> None:
        super().__init__(f"HTTP {getattr(response, 'status_code', '?')}")
        self.response = response


class _BufferedResponse:
    """Nicht mehr noetig - siehe _post_cancellable. Bleibt als Platzhalter,
    falls spaeter ein Response-Wrapper gebraucht wird."""

    def __init__(self, status_code: int, body: bytes) -> None:
        self.status_code = status_code
        self.content = body
        self.text = body.decode("utf-8", "replace")
        self.headers: Dict[str, str] = {}

    def json(self) -> Dict:
        return __import__("json").loads(self.text or "{}")


class LMStudioClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        temperature: float = 0.4,
        max_tokens: int = 512,
        timeout: int = 180,
        api_key: str = "",
        model_fallbacks: str = "",
        vision_model: str = "",
        reasoning_effort: str = "",
        min_interval: float = 0.0,
        ensure_server: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.vision_model = (vision_model or "").strip() or None
        # Optionaler Start-Haken fuer den lokalen Betrieb: wird vor jeder
        # Anfrage aufgerufen und startet den llama.cpp-Server bei Bedarf.
        self._ensure_server = ensure_server
        # Optionales threading.Event, mit dem der Aufrufer eine laufende
        # Anfrage abbrechen kann. Ohne Event verhalten sich alle Aufrufe
        # wie bisher.
        self._cancel_event: Optional[threading.Event] = None
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.api_key = (api_key or "").strip()
        self.reasoning_effort = (reasoning_effort or "").strip()
        # Fallback-Kette bei 429 (Free-Tier-Tageslimit): Beim naechsten Request
        # wird automatisch ein anderes Modell probiert. Die Kette bleibt fuer
        # kurze Zeit "verbraucht", damit eine Tool-Serie nicht wiederholt in
        # ein totes Modell laeuft, und erneuert sich taeglich.
        chains = [(m or "").strip() for m in (model_fallbacks or "").split(",")]
        self._fallback_chain = [m for m in chains if m and m != self.model]
        self._dead_until: Dict[str, float] = {}
        self._last_uses: Dict[str, float] = {}
        self.not_found_hint = (
            MSG_NOT_FOUND if not self.api_key
            else ("Modell-Dienst nicht erreichbar. Pruefe Internetverbindung "
                  "und api_base_url.")
        )
        if ensure_server is not None:
            self.not_found_hint = (
                "Das lokale Modell ist nicht erreichbar. Pruefe in den "
                "Einstellungen das gewaehlte Modell und das Server-Programm.")
        # Pacing: min. Abstand zwischen zwei Anfragen, damit Minuten-Rate-Limits
        # (Free-Tier) nicht schon beim ersten Tool-Roundtrip aufgebraucht werden.
        #
        # Vorher stand hier "getattr(self, 'min_interval', 1.5)". self hat dieses
        # Attribut nie -> es war IMMER 1,5 s und nicht konfigurierbar, also
        # 1,5 s Wartezeit auf JEDE Anfrage. Standard ist jetzt 0 (lokaler
        # LM-Studio-Server braucht kein Pacing); fuer Free-Tier-APIs kann der
        # Aufrufer min_interval=... setzen.
        self._min_interval = max(0.0, float(min_interval))
        self._last_request = 0.0
        self._pacing_lock = threading.Lock()
        # None = unbekannt; False = Modell kann definitiv keine Bilder
        # (z.B. text-only Free-Tier). Wird nach der ersten Vision-Absage
        # gesetzt, damit der Agent keine [VISION_IMAGE]-Bilder mehr schickt.
        self._vision_supported: Optional[bool] = None

        # HTTP-Verbindungen wiederverwenden. Ohne Pooling baut jede Anfrage
        # (auch jeder Tool-Roundtrip) DNS + TCP + TLS neu auf - bei Cloud-
        # Modellen kostet das pro Runde spuerbar Zeit. httpx kann zusaetzlich
        # HTTP/2 (ALPN): eine Verbindung, mehrere Streams, keine neuen
        # Handshakes. Server ohne h2 (z.B. LM Studio lokal) fallen automatisch
        # auf HTTP/1.1 zurueck.
        self._http2_active = False
        # Der httpx-Client wird erst beim ersten echten Request gebaut.
        # Seine Erzeugung laedt CA-Zertifikate und den HTTP/2-Stack und
        # kostete beim Start gemessen ~0,5 s - Zeit, in der das Fenster
        # noch nicht sichtbar ist. Der Client wird thread-sicher nachgeholt.
        self._client: Optional[httpx.Client] = None
        self._client_lock = threading.Lock()

    def _ensure_client(self) -> httpx.Client:
        client = self._client
        if client is None:
            with self._client_lock:
                if self._client is None:
                    self._client = self._build_http_client()
                client = self._client
        return client

    def _build_http_client(self) -> httpx.Client:
        limits = httpx.Limits(
            max_connections=8,
            max_keepalive_connections=8,
            keepalive_expiry=180.0,
        )
        try:
            client = httpx.Client(
                http2=True,
                limits=limits,
                timeout=httpx.Timeout(float(self.timeout), connect=10.0),
                follow_redirects=True,
            )
            self._http2_active = True
            return client
        except ImportError:
            # h2 fehlt: HTTP/1.1 mit Keep-Alive funktioniert weiterhin.
            log.warning(
                "HTTP/2 nicht verfuegbar (pip install 'httpx[http2]') - "
                "nutze HTTP/1.1 mit Keep-Alive."
            )
            return httpx.Client(
                http2=False,
                limits=limits,
                timeout=httpx.Timeout(float(self.timeout), connect=10.0),
                follow_redirects=True,
            )

    def _note_protocol(self, response) -> None:
        """Loggt einmalig, ob die Verbindung wirklich HTTP/2 nutzt."""
        if getattr(self, "_protocol_logged", False):
            return
        self._protocol_logged = True
        version = getattr(response, "http_version", "?")
        log.info("LLM-Verbindung: %s (HTTP/2 %s)", version,
                 "aktiv" if self._http2_active else "aus")

    def _headers(self) -> Dict[str, str]:
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        return {}

    def _prepare_server(self) -> None:
        """Lokalen Modell-Server bei Bedarf starten (vor der Anfrage)."""
        ensure = self._ensure_server
        if ensure is None:
            return
        try:
            ensure()
        except Exception as exc:  # Startfehler nicht verschlucken
            log.warning("Lokaler Modell-Server konnte nicht gestartet werden: %s", exc)

    def warmup(self) -> None:
        """Baut DNS/TCP/TLS im Hintergrund auf, bevor der Nutzer spricht.

        Der erste Cloud-Request zahlt sonst den kompletten Verbindungsaufbau
        (inkl. TLS-Handshake). Ein kurzer /models-Aufruf beim Start waermt die
        Session vor; Fehler werden bewusst ignoriert (Dienst kann spaeter
        starten).
        """
        def _work() -> None:
            try:
                response = self._ensure_client().get(
                    f"{self.base_url}/models",
                    headers=self._headers(),
                    timeout=5,
                )
                self._note_protocol(response)
            except Exception:
                pass

        try:
            threading.Thread(
                target=_work, daemon=True, name="jarvis-llm-warmup"
            ).start()
        except Exception:
            pass

    def close(self) -> None:
        client = self._client
        if client is None:
            return
        try:
            client.close()
        except Exception:
            pass

    def check_connection(self) -> Tuple[bool, str]:
        """Prueft ob der Modell-Dienst erreichbar ist. Gibt (ok, beschreibung) zurueck."""
        try:
            response = self._ensure_client().get(
                f"{self.base_url}/models", headers=self._headers(), timeout=6)
            self._note_protocol(response)
            response.raise_for_status()
            models = response.json().get("data", [])
            names = [str(m.get("id", "?")) for m in models if isinstance(m, dict)]
            if not names:
                return True, "verbunden, aber kein Modell geladen"
            return True, ", ".join(names[:3]) + (" ..." if len(names) > 3 else "")
        except httpx.ConnectError:
            return False, self.not_found_hint
        except httpx.TimeoutException:
            return False, "Zeitueberschreitung beim Verbinden mit dem Modell-Dienst."
        except Exception as exc:
            return False, f"Verbindungsfehler: {exc}"

    def list_models(self) -> List[str]:
        try:
            response = self._ensure_client().get(
                f"{self.base_url}/models", headers=self._headers(), timeout=8)
            self._note_protocol(response)
            response.raise_for_status()
        except httpx.ConnectError as exc:
            raise LMStudioError(self.not_found_hint) from exc
        except httpx.HTTPStatusError as exc:
            status = getattr(exc.response, "status_code", "?")
            if status in (401, 403):
                raise LMStudioError(
                    "API-Schluessel ungueltig oder abgelaufen "
                    f"(HTTP {status}).") from exc
            raise LMStudioError(
                f"Modelle konnten nicht geladen werden (HTTP {status}).") from exc
        except Exception as exc:
            raise LMStudioError(f"Modelle konnten nicht geladen werden: {exc}") from exc
        try:
            data = response.json().get("data", [])
            return [str(m.get("id", "")) for m in data if isinstance(m, dict)]
        except Exception as exc:
            raise LMStudioError("Unerwartete Antwort vom Modell-Dienst.") from exc

    def _base_payload(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Dict:
        """Baut das Standard-Chat-Payload inkl. optionaler Reasoning-Steuerung.

        ``reasoning_effort`` (z.B. 'low'): verkuerzt die Denkzeit von
        Reasoning-Modellen (Qwen3, DeepSeek ...) deutlich - relevant fuer eine
        fluechtige Sprachassistent-Antwort. Leer lassen fuer Standard/None.
        """
        payload: Dict = {
            "model": self.model or "local-model",
            "messages": messages,
            "temperature": float(self.temperature if temperature is None else temperature),
            "max_tokens": int(self.max_tokens if max_tokens is None else max_tokens),
            "stream": False,
        }
        effort = (self.reasoning_effort or "").strip().lower()
        if effort and self._rejects_reasoning_effort():
            # Googles OpenAI-kompatible Schnittstelle quittiert
            # 'reasoning_effort' mit einem leeren Stream (nur
            # Thought-Signaturen, kein Text). Das Feld darf dort nicht mit -
            # sonst bekommt Jarvis auf JEDE Frage eine leere Antwort.
            if not getattr(self, "_warned_reasoning", False):
                self._warned_reasoning = True
                log.warning(
                    "Endpoint unterstuetzt 'reasoning_effort' nicht - Feld wird "
                    "nicht gesendet (sonst leere Antworten)."
                )
            effort = ""
        if effort:
            payload["reasoning_effort"] = effort
        return payload

    def _rejects_reasoning_effort(self) -> bool:
        """True fuer Endpoints, die mit reasoning_effort leer antworten."""
        return "googleapis.com" in (self.base_url or "").lower()

    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        final, _ = self._run(self._base_payload(messages, temperature, max_tokens))
        return final

    def chat_with_reasoning(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Tuple[str, str]:
        """Wie chat(), liefert aber (thought_process, final_response).

        Denkprozesse (reasoning_content der API oder Thinking-Tags im Text)
        werden sauber vom finalen Antworttext getrennt. Der Denkprozess darf
        nie in TTS/GUI landen - dafuer gibt es die zweite Rückgabe.
        """
        return self._run(self._base_payload(messages, temperature, max_tokens))

    # ------------------------------------------------------------------
    # Streaming (Token-fuer-Token) -------------------------------------
    # ------------------------------------------------------------------
    def stream_payload(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Dict:
        """Wie _base_payload, aber mit ``stream: True``."""
        payload = self._base_payload(messages, temperature, max_tokens)
        payload["stream"] = True
        return payload

    def chat_stream(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        on_delta: Optional[Callable[[str], None]] = None,
        on_thought: Optional[Callable[[str], None]] = None,
    ) -> Tuple[str, str]:
        """Chat mit Token-Streaming.

        ``on_delta`` wird fuer JEDES neue Stueck der sichtbaren Antwort
        aufgerufen, ``on_thought`` fuer Denk-Stuecke (reasoning_content).
        Rueckgabe ist wie ``chat_with_reasoning``: (final, thought).

        Faellt ein Server zurueck auf eine nicht-gestreamte JSON-Antwort
        (manche Gateways ignorieren ``stream``), wird diese dennoch korrekt
        geparst - das Streaming ist also nie ein Bruchrisiko.
        """
        payload = self.stream_payload(messages, temperature, max_tokens)
        return self._run_stream(payload, on_delta=on_delta, on_thought=on_thought)

    def _run_stream(
        self,
        payload: Dict,
        on_delta: Optional[Callable[[str], None]] = None,
        on_thought: Optional[Callable[[str], None]] = None,
    ) -> Tuple[str, str]:
        """Streaming-Variante von _run() inkl. Fallback-Kette bei 429/5xx."""
        log.info("LLM-Streaming-Anfrage (%d Nachrichten)",
                 len(payload.get("messages", [])))
        self._prepare_server()
        transient = (500, 502, 503, 504)
        if self._min_interval > 0:
            elapsed = time.monotonic() - self._last_request
            wait = self._min_interval - elapsed
            if wait > 0:
                time.sleep(wait)
        with self._pacing_lock:
            self._last_request = time.monotonic()

        last_exc: Optional[Exception] = None
        last_res = None
        chain = self._candidate_models(payload.get("model") or self.model)
        for model in chain:
            p = dict(payload)
            p["model"] = model
            try:
                try:
                    return self._stream_once(p, on_delta=on_delta, on_thought=on_thought)
                except httpx.ConnectError:
                    if self._ensure_server is None:
                        raise
                    # Lokaler Betrieb: Server ist gerade gestorben/gestartet -
                    # einmal neu starten und die Anfrage wiederholen.
                    log.warning("Lokaler Modell-Server nicht erreichbar - "
                                "starte neu und versuche erneut.")
                    self._prepare_server()
                    return self._stream_once(p, on_delta=on_delta, on_thought=on_thought)
            except _EmptyResponse as exc:
                # Leerer Stream: kein Grund, die ganze Runde zu verlieren -
                # naechstes Modell probieren.
                last_exc = exc
                log.warning("Modell '%s' lieferte keinen Text (%s) - naechstes Modell.",
                            model, exc)
                continue
            except LMStudioRequestCancelled:
                raise
            except _StreamRetry as retry:
                res = retry.response
                last_res = res
                if res is not None and res.status_code == 429 and self._is_day_quota(res):
                    self._dead_until[model] = time.time() + 3600 * 23
                    log.warning("Tageslimit fuer '%s' - Fallback auf naechstes Modell.", model)
                    continue
                if res is not None and res.status_code == 429 and self._is_shared_pool_limit(res):
                    self._dead_until[model] = time.time() + 300
                    log.warning("Free-Pool fuer '%s' ausgelastet - naechstes Modell.", model)
                    continue
                if res is not None and res.status_code in transient:
                    log.warning("Modell '%s' temporärer Fehler HTTP %s - nächstes Modell.",
                                model, res.status_code)
                    last_exc = LMStudioError(f"HTTP {res.status_code}")
                    continue
                if res is not None and res.status_code in (402, 429):
                    last_exc = LMStudioError(f"HTTP {res.status_code}")
                    continue
                if res is not None:
                    self._raise_http_error(res)
                raise LMStudioError(self.not_found_hint) from last_exc
            except httpx.ConnectError as exc:
                last_exc = exc
                log.warning("Verbindungsfehler beim Streaming zu '%s' - naechstes Modell.", model)
                continue
            except httpx.TimeoutException as exc:
                raise LMStudioError(
                    "Das Modell hat zu lange nicht geantwortet (Timeout)."
                ) from exc
            except httpx.HTTPError as exc:
                raise LMStudioError(f"Netzwerkfehler: {exc}") from exc

        if last_res is not None and last_res.status_code in transient:
            raise LMStudioError(
                "Der Modell-Dienst hat gerade einen temporären Fehler "
                f"(HTTP {last_res.status_code}). Bitte in einem Moment nochmal "
                "versuchen."
            )
        if last_res is not None and last_res.status_code == 402:
            raise LMStudioError(
                "Kein Guthaben mehr auf OpenRouter (HTTP 402). Free-Modell als "
                "Hauptmodell waehlen (z.B. 'openrouter/free') oder Guthaben "
                "aufladen."
            )
        names = ", ".join(self._candidate_models(payload.get("model") or self.model)) or self.model
        if isinstance(last_exc, _EmptyResponse):
            raise LMStudioError(
                "Das Modell hat keine Antwort geliefert. Bitte noch einmal "
                "versuchen oder ein anderes Modell waehlen."
            )
        raise LMStudioError(
            "Alle Modelle sind aktuell nicht erreichbar oder im Limit. "
            f"Verfuegbar: {names}."
        )

    def _stream_once(
        self,
        payload: Dict,
        on_delta: Optional[Callable[[str], None]] = None,
        on_thought: Optional[Callable[[str], None]] = None,
    ) -> Tuple[str, str]:
        """Eine einzelne Streaming-Anfrage (SSE) an /chat/completions."""
        with self._ensure_client().stream(
            "POST",
            f"{self.base_url}/chat/completions",
            json=payload,
            headers=self._headers(),
            timeout=httpx.Timeout(float(self.timeout)),
        ) as response:
            self._note_protocol(response)
            if response.status_code != 200:
                try:
                    response.read()  # Body fuer Fehleranalyse laden
                except Exception:
                    pass
                raise _StreamRetry(response)

            final_parts: List[str] = []
            thought_parts: List[str] = []
            raw_fallback: List[str] = []
            saw_sse = False
            for raw_line in response.iter_lines():
                if self._cancel_event is not None and self._cancel_event.is_set():
                    raise LMStudioRequestCancelled()
                if raw_line is None:
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("data:"):
                    saw_sse = True
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except Exception:
                        continue
                    self._consume_stream_obj(obj, final_parts, thought_parts,
                                             on_delta, on_thought)
                else:
                    raw_fallback.append(line)

            # Server hat 'stream' ignoriert -> komplette JSON-Antwort kam am Stueck.
            if not saw_sse and raw_fallback and not final_parts and not thought_parts:
                try:
                    obj = json.loads("".join(raw_fallback))
                except Exception:
                    obj = None
                if isinstance(obj, dict):
                    final, thought = self._choice_from_obj(obj)
                    if final:
                        final_parts.append(final)
                        if callable(on_delta):
                            try:
                                on_delta(final)
                            except Exception:
                                log.exception("on_delta-Callback fehlgeschlagen")
                    if thought:
                        thought_parts.append(thought)
                        if callable(on_thought):
                            try:
                                on_thought(thought)
                            except Exception:
                                log.exception("on_thought-Callback fehlgeschlagen")

            final = "".join(final_parts)
            thought = "".join(thought_parts)
            if not final.strip():
                if thought.strip():
                    raise _EmptyResponse(
                        "Das Modell hat nur gedacht, aber keine Antwort "
                        "gegeben (leere finale Antwort)."
                    )
                raise _EmptyResponse("Das Modell hat eine leere Antwort gegeben.")
            return final, thought

    @staticmethod
    def _consume_stream_obj(
        obj: Dict,
        final_parts: List[str],
        thought_parts: List[str],
        on_delta: Optional[Callable[[str], None]],
        on_thought: Optional[Callable[[str], None]],
    ) -> None:
        """Zieht aus einem SSE-Chunk den Text (und ggf. Denktext)."""
        try:
            choices = obj.get("choices") or []
        except Exception:
            return
        if not choices:
            return
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        if isinstance(content, list):
            content = "".join(
                (item.get("text") or "") if isinstance(item, dict) else str(item or "")
                for item in content
            )
        if isinstance(content, str) and content:
            final_parts.append(content)
            if callable(on_delta):
                try:
                    on_delta(content)
                except Exception:
                    log.exception("on_delta-Callback fehlgeschlagen")
        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
        if isinstance(reasoning, str) and reasoning:
            thought_parts.append(reasoning)
            if callable(on_thought):
                try:
                    on_thought(reasoning)
                except Exception:
                    log.exception("on_thought-Callback fehlgeschlagen")

    @staticmethod
    def _choice_from_obj(obj: Dict) -> Tuple[str, str]:
        """Liest (final, thought) aus einer nicht-gestreamten Chat-Antwort."""
        from jarvis.ai.thought_parser import extract_reasoning, split_reasoning

        try:
            message = obj["choices"][0]["message"]
        except Exception:
            return "", ""
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                (item.get("text") or "") if isinstance(item, dict) else str(item or "")
                for item in content
            )
        content = content if isinstance(content, str) else ""
        api_thought = extract_reasoning(message)
        thought, final = split_reasoning(content.strip())
        if api_thought:
            thought = (thought + "\n\n" + api_thought).strip()
        return final.strip(), thought.strip()

    def chat_vision(
        self,
        image_data_url: str,
        prompt: str,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Sendet ein Bild (Data-URL) + Textfrage an ein Vision-Modell."""
        payload = {
            "model": self.vision_model or self.model or "local-model",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url",
                         "image_url": {"url": image_data_url}},
                    ],
                }
            ],
            "max_tokens": int(self.max_tokens if max_tokens is None
                              else max_tokens),
            "stream": False,
        }
        effort = (self.reasoning_effort or "").strip().lower()
        if effort:
            payload["reasoning_effort"] = effort
        final, _ = self._run(payload)
        # Manche Free-Tier-Routen (z.B. Qwen3.8-27B:free auf OpenRouter)
        # akzeptieren keine Bilder und antworten wörtlich damit. Das muss als
        # Vision-Fehler gemeldet werden, damit der Aufrufer auf einen lokalen
        # Fallback (z.B. Bildschirm-OCR) zurueckfaellt statt den Text vorzulesen.
        low = (final or "").lower()
        vision_unusable = any(
            marker in low
            for marker in (
                "does not support image input",
                "cannot read", "cannot process image",
                "no image input", "doesn't support images",
                "doesn't understand images", "vision is not",
                "image input is not supported",
            )
        )
        if vision_unusable:
            self._vision_supported = False
            raise LMStudioError(
                "Das Modell unterstuetzt keine Bilder (Free-Tier/Text-only). "
                "Lokale Bildanalyse wird genutzt."
            )
        self._vision_supported = True
        return final

    def vision_supported(self) -> bool:
        """Ob das Modell nachweislich Bilder sieht (nach Erstabfrage bekannt).

        Vor dem ersten Vision-Versuch gilt ein Modell als vision-faehig, falls
        ein Vision-Modell konfiguriert ist; nach einer Absage bleibt es False.
        """
        if self._vision_supported is not None:
            return bool(self._vision_supported)
        return bool((self.vision_model or self.model or "").strip() not in ("", "local-model"))

    @staticmethod
    def _retry_after(response) -> Optional[float]:
        """Liest den 'Retry-After'-Header des Dienstes aus."""
        try:
            header = response.headers.get("Retry-After", "")
            if header and header.strip().isdigit():
                return max(1.0, float(header.strip()))
        except Exception:
            pass
        return None

    def _is_day_quota(self, response) -> bool:
        """Erkennt ein Tageslimit (Google Free-Tier: 'per day / per project')."""
        if response is None:
            return False
        text = response.text or ""
        for marker in (
            "PerDay", "per day", "free_tier_requests", "current quota",
            "RESOURCE_EXHAUSTED",
        ):
            if marker in text:
                return True
        return False

    def _is_shared_pool_limit(self, response) -> bool:
        """Erkennt den ausgelasteten geteilten Free-Pool (OpenRouter '429').

        Solche Limits sind kurzzeitig und modell-bezogen: Es macht keinen Sinn,
        lange zu warten - stattdessen probiert Jarvis beim naechsten Request
        automatisch das Fallback-Modell aus der Kette.
        """
        if response is None:
            return False
        text = response.text or ""
        for marker in (
            "rate-limited upstream", "shared_pool", "is_byok",
            "upstream_provider_shared_pool",
        ):
            if marker in text:
                return True
        return False

    def _candidate_models(self, primary: Optional[str] = None) -> List[str]:
        """Modell-Kette: primaeres zuerst, dann Fallbacks ohne aktives Tageslimit.

        ``primary`` ist das im Payload angegebene Modell (z.B. das Vision-Modell
        bei Bildanfragen) und wird NICHT durch das reine Text-Modell ersetzt.
        """
        now = time.time()
        models = [(primary or self.model)]
        models += [m for m in self._fallback_chain
                   if m != models[0] and self._dead_until.get(m, 0.0) < now]
        # Duplikate entfernen, Reihenfolge behalten.
        seen = set()
        return [m for m in models if not (m in seen or seen.add(m))]

    def _run(self, payload: Dict) -> Tuple[str, str]:
        """Sendet den Chat und liefert (final_response, thought_process)."""
        log.info("LLM-Anfrage (%d Nachrichten)", len(payload.get("messages", [])))
        self._prepare_server()
        transient = (500, 502, 503, 504)
        # Pacing: warte, falls die letzte Anfrage zu kurz her ist (Free-Tier).
        if self._min_interval > 0:
            elapsed = time.monotonic() - self._last_request
            wait = self._min_interval - elapsed
            if wait > 0:
                time.sleep(wait)
        with self._pacing_lock:
            self._last_request = time.monotonic()

        last_exc: Optional[Exception] = None
        last_res = None
        chain = self._candidate_models(payload.get("model") or self.model)
        for model in chain:
            res, pure_429 = self._request_model(payload, model, transient)
            if res is not None and res.status_code == 200:
                return self._parse_choice(res)
            if res is not None:
                last_res = res
            if res is not None and res.status_code == 429 and self._is_day_quota(res):
                # Tageslimit fuer dieses Modell -> ausschalten und naechstes.
                self._dead_until[model] = time.time() + 3600 * 23
                log.warning("Tageslimit fuer '%s' - Fallback auf naechstes Modell.", model)
                continue
            if res is not None and res.status_code == 429 and self._is_shared_pool_limit(res):
                # Geteilter Free-Pool kurz voll -> dieses Modell 5 Minuten meiden
                # und naechstes probieren.
                self._dead_until[model] = time.time() + 300
                log.warning(
                    "Free-Pool fuer '%s' ausgelastet - Fallback auf naechstes Modell.",
                    model)
                continue
            if res is not None and res.status_code in transient:
                # Temporaerer Serverfehler (5xx) -> naechstes Modell probieren,
                # nicht sofort mit "Modell nicht gefunden" aufgeben.
                log.warning(
                    "Modell '%s' temporärer Fehler HTTP %s - nächstes Modell probieren.",
                    model, res.status_code)
                last_exc = LMStudioError(f"HTTP {res.status_code}")
                continue
            if res is not None and res.status_code == 402:
                # Bezahltes Modell ohne Guthaben -> auf Free-Modell ausweichen
                # statt direkt abzubrechen.
                log.warning(
                    "Modell '%s' meldet HTTP 402 (kein Guthaben) - nächstes Modell "
                    "probieren.", model)
                last_exc = LMStudioError("HTTP 402: kein Guthaben")
                continue
            # Kein Tageslimit, aber dennoch Abbruch (Fehler) -> aussteigen.
            if res is not None:
                self._raise_http_error(res)
            raise LMStudioError(self.not_found_hint) from last_exc

        if last_res is not None and last_res.status_code in transient:
            raise LMStudioError(
                "Der Modell-Dienst hat gerade einen temporären Fehler "
                f"(HTTP {last_res.status_code}). Bitte in einem Moment nochmal "
                "versuchen."
            )
        if last_res is not None and last_res.status_code == 402:
            raise LMStudioError(
                "Kein Guthaben mehr auf OpenRouter (HTTP 402). Free-Modell als "
                "Hauptmodell waehlen (z.B. 'openrouter/free') oder Guthaben "
                "aufladen."
            )
        names = ", ".join(self._candidate_models(payload.get("model") or self.model)) or self.model
        raise LMStudioError(
            "Alle Modelle sind aktuell im Tageslimit (Free-Tier). "
            f"Verfuegbar: {names}. Versuch es morgen erneut oder verwende einen "
            "anderen Anbieter/Key."
        )

    def _post_cancellable(self, url: str, payload: Dict):
        """POST, bei dem ein Abbruch sofort zurueckkehrt.

        Warum das aufwendig ist: Ein Cloud-Modell schickt die HTTP-Header
        erst, wenn es mit dem Denken fertig ist. ``httpx.post`` blockiert
        also bereits in der Kopfzeile - weder Streaming noch ein
        Watchdog auf dem Socket kommen dort rechtzeitig.

        Deshalb laeuft die Anfrage in einem eigenen Thread, waehrend der
        Aufrufer das Abbruch-Flag beobachtet. Beim Abbruch kehren wir sofort
        zurueck und verwerfen das Ergebnis. Der Hilfsthread beendet sich von
        allein, sobald das Modell antwortet oder der Timeout greift.
        """
        box: Dict = {}
        done = threading.Event()

        def _worker() -> None:
            try:
                response = self._ensure_client().post(
                    url,
                    json=payload,
                    headers=self._headers(),
                    timeout=httpx.Timeout(float(self.timeout)),
                )
                self._note_protocol(response)
                box["response"] = response
            except Exception as exc:  # noqa: BLE001
                box["exc"] = exc
            finally:
                done.set()

        worker = threading.Thread(target=_worker, daemon=True,
                                  name="JarvisLLMRequest")
        worker.start()

        event = self._cancel_event
        while not done.wait(0.15):
            if event is not None and event.is_set():
                # Kein Versuch, den Thread zu retten: die Antwort ist
                # unerwuenscht. Er endet von allein und wird verworfen.
                raise LMStudioRequestCancelled()

        if "exc" in box:
            raise box["exc"]
        return box.get("response")

    def _request_model(self, payload: Dict, model: str, transient: tuple) -> tuple:
        """Sendet den Chat an ein Modell, inkl. Retries bei 5xx/Minuten-Limit.

        Liefert (None, False) wenn alle Versuche mit Netzwerkfehler endeten,
        oder (response, pure_429) mit der letzten Antwort.
        """
        p = dict(payload)
        p["model"] = model
        response = None
        last_exc: Optional[Exception] = None
        # 429 unterscheiden: Minuten-Limit -> kurze Retries mit Retry-After.
        # Tageslimit (day quota) -> sofort weiter zum naechsten Modell.
        for attempt in (1, 2, 3, 4):
            try:
                response = self._post_cancellable(
                    f"{self.base_url}/chat/completions", p)
                if response.status_code == 429 and not self._is_day_quota(response) and attempt < 4:
                    pause = self._retry_after(response) or {
                        1: 5.0, 2: 10.0, 3: 20.0
                    }[attempt]
                    pause = min(pause, 40.0)
                    log.warning(
                        "Minuten-Rate-Limit (HTTP 429, '%s') - Wiederholungsversuch in %.0f s",
                        model, pause)
                    time.sleep(pause)
                    continue
                if response.status_code in (500, 502, 503, 504) and attempt < 3:
                    # Temporaerer Upstream-Fehler (z.B. Google Gemini 503) -
                    # einmal kurz warten und erneut versuchen, bevor die
                    # Fallback-Kette gewechselt wird.
                    pause = {1: 1.5, 2: 3.0}[attempt]
                    log.warning(
                        "Upstream-Fehler HTTP %s ('%s') - Wiederholung in %.1f s",
                        response.status_code, model, pause)
                    time.sleep(pause)
                    continue
                return (response, response.status_code == 429)
            except LMStudioRequestCancelled:
                # Nutzer hat abgebrochen: nicht als Fehler melden, keine
                # weiteren Versuche, keine Fallback-Modelle durchprobieren.
                raise
            except httpx.ConnectError as exc:
                last_exc = exc
                if attempt < 3:
                    log.warning(
                        "Verbindungsfehler zu '%s' (Versuch %d/4) - erneut",
                        model, attempt)
                    # Lokaler Server: ggf. neu starten, bevor erneut gefragt wird.
                    self._prepare_server()
                    time.sleep({1: 1.0, 2: 3.0}[attempt])
                    continue
            except httpx.TimeoutException as exc:
                raise LMStudioError(
                    "Das Modell hat zu lange nicht geantwortet (Timeout)."
                ) from exc
            except httpx.HTTPError as exc:
                raise LMStudioError(f"Netzwerkfehler: {exc}") from exc
        if last_exc is not None:
            log.error("Alle Versuche fuer '%s' fehlgeschlagen: %s", model, last_exc)
        return (None, False)

    def set_cancel_event(self, event) -> None:
        """Abbruch-Flag teilen (z.B. das des Agenten)."""
        self._cancel_event = event

    def _parse_choice(self, response) -> Tuple[str, str]:
        """Liest die Antwort und trennt Denkprozess von finaler Antwort.

        Nutzt (1) explizites reasoning_content der API (DeepSeek R1 u.a.)
        und (2) Thinking-Tags im Text. Liefert (final_response, thought).
        """
        from jarvis.ai.thought_parser import extract_reasoning, split_reasoning

        try:
            message = response.json()["choices"][0]["message"]
        except Exception as exc:
            raise LMStudioError(
                "Ungueltige Antwortstruktur vom Modell-Dienst erhalten."
            ) from exc
        content = message.get("content")
        if isinstance(content, list):
            # Manche Gateways liefern Content als Liste von Text-Teilen.
            parts = []
            for item in content:
                if isinstance(item, dict):
                    parts.append(item.get("text") or "")
                elif isinstance(item, str):
                    parts.append(item)
            content = "\n".join(parts)
        if not isinstance(content, str):
            raise LMStudioError("Das Modell hat keinen Text zurueckgegeben.")
        content = content.strip()
        if not content:
            raise LMStudioError("Das Modell hat eine leere Antwort gegeben.")

        api_thought = extract_reasoning(message)
        thought, final = split_reasoning(content)
        if api_thought:
            thought = (thought + "\n\n" + api_thought).strip()
        if not final.strip():
            # Kein finaler Antworttext (z.B. Free-Tier-Block kommt als 403,
            # aber einige Gateways liefern nach einem Tool-Roundtrip nur
            # reasoning). Leere Antworten werden als verstaendlicher Fehler
            # gemeldet statt als stille Nicht-Antwort.
            if thought.strip():
                raise LMStudioError(
                    "Das Modell hat nur gedacht, aber keine Antwort "
                    "gegeben (leere finale Antwort)."
                )
            raise LMStudioError("Das Modell hat eine leere Antwort gegeben.")
        return final, thought

    def _raise_http_error(self, response) -> None:
        if response.status_code in (500, 502, 503, 504):
            log.warning("Modell-Dienst-Fehler %s: %s",
                        response.status_code, response.text[:300])
            # Frueher nur geloggt - der Aufrufer fiel danach in die
            # "Modell nicht gefunden"-Meldung. Klar benennen, was ist.
            raise LMStudioError(
                f"Der Modell-Dienst ist gerade nicht erreichbar "
                f"(HTTP {response.status_code}). Bitte in einem Moment nochmal "
                "versuchen."
            )
        elif response.status_code == 402:
            raise LMStudioError(
                "Kein Guthaben mehr auf dem Anbieter (HTTP 402). Free-Modell "
                "waehlen (z.B. 'openrouter/free') oder Guthaben aufladen."
            )
        elif response.status_code == 404:
            raise LMStudioError(
                "Modell oder Endpunkt nicht gefunden (404). Stimmt 'model_name' "
                "mit dem Dienst ueberein?"
            )
        elif response.status_code in (401, 403):
            hint = ""
            try:
                text = response.text or ""
            except Exception:
                text = ""
            if "FreeTierError" in text or "free tier" in text.lower():
                hint = (
                    "OpenCode Zen: Der Free-Tier-Key funktioniert nur "
                    "innerhalb der OpenCode-App, nicht fuer externe "
                    "Programme wie Jarvis. Nutze einen eigenen API-Key "
                    "(kostenpflichtig) oder lokal Ollama/LM Studio."
                )
            elif "1010" in text:
                hint = (
                    "Der Zugriff wurde vom Anbieter (Cloudflare) abgelehnt. "
                    "Pruefe Internetverbindung und api_base_url."
                )
            raise LMStudioError(
                f"API-Schluessel ungueltig oder ohne Zugriff (HTTP "
                f"{response.status_code}). {hint}".strip()
            )
        elif response.status_code == 429:
            text = ""
            try:
                text = response.text or ""
            except Exception:
                text = ""
            hint = ""
            if "rate-limited upstream" in text or "shared_pool" in text or "is_byok" in text:
                hint = (
                    "Der geteilte Free-Tier-Pool dieses Modells ist gerade "
                    "ausgelastet. Warte kurz oder nutze ein anderes Free-Modell; "
                    "bei eigener OpenAI-Provider-Route (BYOK) entfaellt dieses Limit."
                )
            raise LMStudioError(
                "Rate-Limit erreicht (429) - kurz warten oder anderes Modell "
                f"nutzen. {hint}".strip()
            )
        elif response.status_code >= 400:
            log.warning("Modell-Dienst-Fehler %s: %s",
                        response.status_code, response.text[:300])
            raise LMStudioError(
                "Das Cloud-Modell ist gerade kurzzeitig nicht erreichbar "
                f"(Fehler {response.status_code}). Bitte versuch es in "
                "einem Moment nochmal."
            )
        else:
            raise LMStudioError(
                f"Unerwartete Antwort vom Modell-Dienst (HTTP {response.status_code})."
            )
