from pathlib import Path
import hashlib, json, pathlib, re, subprocess, sys, time, urllib.request

BASE = pathlib.Path(str(Path(__file__).resolve().parent))
CFG_PATH = BASE / "tts_config.json"
CACHE_DIR = BASE / "tts_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
_mute_until = 0.0

def _norm(t):
    return re.sub(r"\s+", " ", t.strip().lower()).strip(" .,!?;:\"'«»")

def _fish(text, out, cfg):
    body = json.dumps({
        "text": text, "reference_id": cfg["reference_id"],
        "format": "mp3", "language": "ru", "normalize": True, "latency": "balanced"
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.fish.audio/v1/tts", data=body, method="POST",
        headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json", "model": cfg.get("model", "s2.1-pro-free")}
    )
    with urllib.request.urlopen(req, timeout=cfg.get("timeout", 6)) as r:
        data = r.read()
    if len(data) < 512: raise RuntimeError("empty audio")
    out.write_bytes(data)
def _edge(text, out, cfg):
    cmd = [sys.executable, "-m", "edge_tts", "--voice", cfg.get("edge_voice", "ru-RU-DmitryNeural"),
           f"--pitch={cfg.get('edge_pitch', '-6Hz')}", f"--rate={cfg.get('edge_rate', '-5%')}", "--text", text, "--write-media", str(out)]
    subprocess.run(cmd, check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def get_audio(text, cache=True):
    global _mute_until
    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8-sig"))
    norm = _norm(text)
    if not norm: return "", "empty"
    h = hashlib.md5(f"{cfg.get('reference_id','')}|{norm}".encode("utf-8")).hexdigest()
    cached = CACHE_DIR / f"{h}.mp3"
    if cache and cached.exists() and cached.stat().st_size > 512:
        return str(cached), "cache"
    if cfg.get("api_key") and cfg.get("reference_id") and len(text) <= cfg.get("fish_max_chars", 220) and time.time() >= _mute_until:
        try:
            target = cached if cache else (CACHE_DIR / "_tmp_fish.mp3")
            _fish(text, target, cfg)
            return str(target), "fish"
        except Exception as e:
            print(f"[TTS] Fish -> edge fallback: {e}")
            _mute_until = time.time() + (cfg.get("cooldown_sec", 600) if any(c in str(e) for c in ("401","402","403","429")) else 30)
    tmp = CACHE_DIR / "_tmp_edge.mp3"
    _edge(text, tmp, cfg)
    return str(tmp), "edge"

if __name__ == "__main__":
    phrase = "Свет в комнате выключен, сэр."
    for i in (1, 2):
        t0 = time.time()
        path, src = get_audio(phrase)
        print(f"Run {i}: {src} | {time.time()-t0:.2f}s | {path}")