from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
import time
from pathlib import Path

PROVIDERS_FILE = Path(r"./\providers.json")

_state_lock = threading.Lock()
_cmd_exec_lock = threading.Lock()
_ui_state = {
    "state": "IDLE",
    "mic_muted": False,
    "user_text": "",
    "jarvis_text": "Системы в норме. Ожидаю команду, сэр.",
}
_on_cmd_fn = None
_on_sync_cmd_fn = None
_actions = {}
_bridge_token = ""


def ensure_bridge_token() -> str:
    """Читает или генерирует секретный Bearer-токен в providers.json."""
    global _bridge_token
    if _bridge_token:
        return _bridge_token
    cfg = {}
    if PROVIDERS_FILE.exists():
        try:
            cfg = json.loads(PROVIDERS_FILE.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    token = cfg.get("bridge_token", "").strip()
    if not token:
        token = "jarvis_" + secrets.token_hex(12)
        cfg["bridge_token"] = token
        PROVIDERS_FILE.write_text(json.dumps(cfg, indent=4, ensure_ascii=False), encoding="utf-8")
    _bridge_token = token
    return token


def set_state(new_state: str, user_text: str | None = None, jarvis_text: str | None = None):
    with _state_lock:
        _ui_state["state"] = new_state
        if user_text is not None:
            _ui_state["user_text"] = user_text
        if jarvis_text is not None:
            _ui_state["jarvis_text"] = jarvis_text


def set_mic_muted(muted: bool):
    with _state_lock:
        _ui_state["mic_muted"] = bool(muted)


class _NetworkBridgeHandler(BaseHTTPRequestHandler):
    def _is_localhost(self) -> bool:
        ip = self.client_address[0]
        return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _is_authorized(self) -> bool:
        if self._is_localhost():
            return True
        token = ensure_bridge_token()
        auth_hdr = self.headers.get("Authorization", "").strip()
        api_hdr = self.headers.get("X-Api-Key", "").strip()
        return auth_hdr == f"Bearer {token}" or api_hdr == token

    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Api-Key")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send_json(204, {})

    def do_GET(self):
        if self.path.startswith("/api/health"):
            with _state_lock:
                st = _ui_state["state"]
            self._send_json(200, {"ok": True, "host": "RAVENCHIK_ARC", "state": st})
            return

        if self.path.startswith("/api/state"):
            if not self._is_authorized():
                self._send_json(401, {"ok": False, "error": "Unauthorized"})
                return
            with _state_lock:
                snap = dict(_ui_state)
            self._send_json(200, snap)
            return

        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self):
        if not self._is_authorized():
            self._send_json(401, {"ok": False, "error": "Invalid or missing Bearer token"})
            return

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8", errors="ignore") if length else "{}"
        try:
            data = json.loads(raw)
        except Exception:
            data = {}

        # 1. Быстрые кнопки Wallpaper Engine (асинхронно)
        if self.path.startswith("/api/cmd"):
            action = data.get("action", "")
            text = str(data.get("text", "")).strip()
            if action in _actions and _actions[action]:
                threading.Thread(target=_actions[action], daemon=True).start()
            elif text and _on_cmd_fn:
                threading.Thread(target=_on_cmd_fn, args=(text,), daemon=True).start()
            self._send_json(200, {"ok": True})
            return

        # 2. Сетевой API-мост для Home Assistant / MacroDroid / Яндекс Станции (синхронный возврат ответа)
        if self.path.startswith("/api/command"):
            text = str(data.get("text", "")).strip()
            speak_on_pc = bool(data.get("speak", False))
            if not text:
                self._send_json(400, {"ok": False, "error": "Field 'text' is required"})
                return

            t0 = time.time()
            with _cmd_exec_lock:
                reply_text = _on_sync_cmd_fn(text, speak_on_pc) if _on_sync_cmd_fn else "Ядро не привязано."

            self._send_json(200, {
                "ok": True,
                "query": text,
                "reply": reply_text,
                "spoken_on_pc": speak_on_pc,
                "elapsed_sec": round(time.time() - t0, 2),
            })
            return

        self._send_json(404, {"ok": False, "error": "Not found"})

    def log_message(self, format, *args):
        pass


def start_local_ui_bridge(on_command_fn, action_callbacks: dict | None = None, on_sync_command_fn=None, port: int = 8765):
    """Запускает HTTP-мост на 0.0.0.0:8765 (локальный UI + защищенный LAN API)."""
    global _on_cmd_fn, _on_sync_cmd_fn, _actions
    _on_cmd_fn = on_command_fn
    _on_sync_cmd_fn = on_sync_command_fn
    _actions = action_callbacks or {}
    token = ensure_bridge_token()

    def _serve():
        try:
            server = ThreadingHTTPServer(("0.0.0.0", port), _NetworkBridgeHandler)
            print(f"[🌐 LAN Bridge] Сетевой мост активен на 0.0.0.0:{port} (Токен: {token})")
            server.serve_forever()
        except Exception as e:
            print(f"[!] Сетевой мост (0.0.0.0:{port}) не запущен: {e}")

    threading.Thread(target=_serve, daemon=True).start()