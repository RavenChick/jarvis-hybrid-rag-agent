import array
import json
import time
import urllib.request
import zipfile
from pathlib import Path

import pyaudio
import speech_recognition as sr
import vosk

# Отключаем лишние технические логи движка Kaldi/Vosk в консоли
vosk.SetLogLevel(-1)

AGENT_DIR = Path(str(Path(__file__).resolve().parent))
MODELS_DIR = AGENT_DIR / "models"
VOSK_MODEL_NAME = "vosk-model-small-ru-0.22"
VOSK_MODEL_PATH = MODELS_DIR / VOSK_MODEL_NAME
VOSK_MODEL_URL = f"https://alphacephei.com/vosk/models/{VOSK_MODEL_NAME}.zip"

SAMPLE_RATE = 16000
CHUNK_SIZE = 3200  # 0.2 секунды аудио за один шаг (мгновенная реакция)

_vosk_model = None
_google_recognizer = sr.Recognizer()


def ensure_vosk_model() -> vosk.Model:
    """Проверяет наличие локальной модели Vosk (45 МБ) и скачивает её при первом запуске."""
    global _vosk_model
    if _vosk_model is not None:
        return _vosk_model

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    if not VOSK_MODEL_PATH.exists():
        zip_path = MODELS_DIR / f"{VOSK_MODEL_NAME}.zip"
        print(f"[*] Первичный запуск: скачиваю локальную голосовую модель {VOSK_MODEL_NAME} (~45 МБ)...")
        urllib.request.urlretrieve(VOSK_MODEL_URL, str(zip_path))
        print("[*] Распаковываю модель...")
        with zipfile.ZipFile(str(zip_path), "r") as zf:
            zf.extractall(str(MODELS_DIR))
        zip_path.unlink(missing_ok=True)
        print("[+] Локальная модель Vosk успешно установлена!")

    print("[*] Загружаю локальную модель распознавания Vosk в ОЗУ...")
    _vosk_model = vosk.Model(str(VOSK_MODEL_PATH))
    return _vosk_model


_WHISPER_HALLUC = ("субтитры", "подписывайтесь", "продолжение следует", "спасибо за просмотр", "dimatorzok", "ставьте лайк")
def _groq_whisper_stt(raw_pcm_bytes: bytes) -> tuple[str | None, bool]:
    import io, uuid, wave
    cfg = json.loads((AGENT_DIR / "providers.json").read_text(encoding="utf-8-sig")).get("providers", {})
    key = (cfg.get("groq") or cfg.get("groq_120b") or {}).get("api_key", "")
    if not key or "ВСТАВЬ" in key: return None, False
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(SAMPLE_RATE); wf.writeframes(raw_pcm_bytes)
    bnd = uuid.uuid4().hex
    parts = []
    for k, v in (("model", "whisper-large-v3-turbo"), ("language", "ru"), ("response_format", "verbose_json"), ("temperature", "0")):
        parts.append(f"--{bnd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    parts.append(f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\nContent-Type: audio/wav\r\n\r\n".encode("utf-8") + buf.getvalue() + f"\r\n--{bnd}--\r\n".encode("utf-8"))
    req = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions", data=b"".join(parts),
        headers={"Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={bnd}", "User-Agent": "Jarvis/1.0"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    segs = data.get("segments") or []
    if segs and all(seg.get("no_speech_prob", 0) > 0.65 or seg.get("avg_logprob", 0) < -1.0 for seg in segs):
        return "", True
    txt = (data.get("text") or "").strip()
    if not txt or any(h in txt.lower() for h in _WHISPER_HALLUC):
        return None, False
    return txt, False
def refine_buffer_with_google(raw_pcm_bytes: bytes, fallback_text: str) -> str:
    if not raw_pcm_bytes or len(raw_pcm_bytes) < SAMPLE_RATE:
        return fallback_text
    try:
        w_txt, is_silence = _groq_whisper_stt(raw_pcm_bytes)
        if is_silence:
            print("  [🔇 Groq Whisper: тишина/шум]")
            return "" if len(fallback_text.split()) <= 2 else fallback_text
        if w_txt:
            print(f"  [🎙️ Точная диктовка Groq Whisper]: {w_txt}")
            return w_txt
    except Exception as e:
        print(f"  [!] Groq Whisper -> Google STT ({e})")
    try:
        audio_data = sr.AudioData(raw_pcm_bytes, SAMPLE_RATE, 2)
        text = _google_recognizer.recognize_google(audio_data, language="ru-RU").strip()
        if text:
            print(f"  [☁️ Точная диктовка Google STT]: {text}")
            return text
    except Exception:
        pass
    return fallback_text


def listen_stream_phrase(
    mic_index: int | None,
    wake_words: tuple[str, ...],
    require_wake_word: bool = True,
    max_wait_seconds: float = 4.0,
    play_beep_fn=None,
) -> tuple[str | None, bytes]:
    """
    Потоковое прослушивание микрофона через Vosk:
    - Распознает речь прямо во время произнесения (задержка после фразы ~0.05 сек).
    - Если человек сказал только 'Джарвис' и сделал паузу — сразу подает сигнал и ждет команду.
    - Возвращает (распознанный_текст, сырой_PCM_буфер_для_гибридной_диктовки).
    """
    model = ensure_vosk_model()
    rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)

    p = pyaudio.PyAudio()
    stream = None
    try:
        stream = p.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=SAMPLE_RATE,
            input=True,
            input_device_index=mic_index,
            frames_per_buffer=CHUNK_SIZE,
        )
        stream.start_stream()

        if not require_wake_word:
            if play_beep_fn:
                play_beep_fn()
            print("\n[🎤 МИКРОФОН ОТКРЫТ (Локальный поток Vosk) — ГОВОРИТЕ!]")

        start_time = time.time()
        speech_started = False
        wake_triggered_inline = False
        pcm_frames = bytearray()
        silence_chunks = 0
        max_silence_chunks = 2  # ~0.4 сек тишины после речи = мгновенный конец фразы

        while True:
            data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
            samples = array.array("h", data)
            peak = max((abs(s) for s in samples), default=0)

            if peak > 220:
                speech_started = True
                silence_chunks = 0
            elif speech_started:
                silence_chunks += 1

            # Если ждем команду по F9 или после слова "Джарвис", но в эфире тишина дольше лимита
            if not speech_started and (time.time() - start_time) > max_wait_seconds:
                return None, b""

            if speech_started:
                pcm_frames.extend(data)

            is_final = rec.AcceptWaveform(data)

            if not is_final:
                part = json.loads(rec.PartialResult()).get("partial", "").strip().lower()
                # Если в фоновом режиме услышали само слово "Джарвис" и человек замолчал на 0.4 сек —
                # сразу подаем звуковой сигнал, не заставляя ждать!
                if require_wake_word and not wake_triggered_inline and part in wake_words and silence_chunks >= 2:
                    wake_triggered_inline = True
                    require_wake_word = False
                    rec.Reset()
                    pcm_frames.clear()
                    speech_started = False
                    silence_chunks = 0
                    start_time = time.time()
                    max_wait_seconds = 6.0
                    if play_beep_fn:
                        play_beep_fn()
                    print("\n[🎤 Джарвис слушает — ГОВОРИТЕ КОМАНДУ!]")
                    continue

            if is_final or (speech_started and silence_chunks >= max_silence_chunks and len(pcm_frames) > SAMPLE_RATE // 2):
                res_json = json.loads(rec.FinalResult())
                text = res_json.get("text", "").strip()
                if not text:
                    return None, b""

                # Если человек сказал просто "Джарвис" и остановился — пикаем и слушаем саму команду
                if require_wake_word and text.lower() in wake_words:
                    require_wake_word = False
                    rec.Reset()
                    pcm_frames.clear()
                    speech_started = False
                    silence_chunks = 0
                    start_time = time.time()
                    max_wait_seconds = 6.0
                    if play_beep_fn:
                        play_beep_fn()
                    print("\n[🎤 Джарвис слушает — ГОВОРИТЕ КОМАНДУ!]")
                    continue

                return text, bytes(pcm_frames)

    except Exception as e:
        print(f"[!] Ошибка аудиопотока: {e}")
        time.sleep(0.5)
        return None, b""
    finally:
        if stream is not None:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
        p.terminate()