import shutil
import subprocess
import sys
from pathlib import Path

VOICE_PACK_DIR = Path(r"./\voice_pack")
PACK_NAME = sys.argv[1] if len(sys.argv) > 1 else "jarvis-og"

# Учитываем вложенную папку /ru, которая видна на скриншоте репозитория
RAW_BASE = f"https://raw.githubusercontent.com/Priler/jarvis/master/resources/sound/voices/{PACK_NAME}/ru"

FILES_MAP = {
    "greet": ["reply1.wav", "reply2.wav", "reply3.wav"],
    "ok": ["ok1.wav", "ok2.wav", "ok3.wav", "ok4.wav"],
    "run": ["run.wav"],
    "ready": ["ready.wav"],
    "thanks": ["thanks.wav"],
    "game_mode": ["game_mode.wav"],
    "joke": ["joke1.wav", "joke2.wav", "joke3.wav", "joke4.wav", "joke5.wav"],
    "stupid": ["stupid.wav"],
    "not_found": ["not_found.wav"],
}


def download_file_robust(url: str, dest: Path) -> bool:
    """Скачивает файл через встроенный системный curl.exe с 3 попытками и обходом SSL-ошибок."""
    res = subprocess.run(
        ["curl.exe", "-k", "-L", "--retry", "3", "--retry-delay", "1", "-s", "-f", "-o", str(dest), url],
        capture_output=True
    )
    return res.returncode == 0 and dest.exists() and dest.stat().st_size > 512


def main():
    print(f"[*] Очищаю папку {VOICE_PACK_DIR}...")
    if VOICE_PACK_DIR.exists():
        shutil.rmtree(VOICE_PACK_DIR, ignore_errors=True)

    print(f"[*] Скачиваю оригинальный голос Бориса Шувалова ({PACK_NAME}/ru)...")
    count = 0
    for folder, filenames in FILES_MAP.items():
        target_dir = VOICE_PACK_DIR / folder
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in filenames:
            url = f"{RAW_BASE}/{fname}"
            out_file = target_dir / fname
            if download_file_robust(url, out_file):
                print(f"  [+] Скачан: {folder}/{fname} ({out_file.stat().st_size // 1024} КБ)")
                count += 1
            else:
                print(f"  [!] Не удалось скачать: {url}")

    print(f"\n[✓] Готово! Установлено {count} из 18 оригинальных сэмплов в {VOICE_PACK_DIR}")


if __name__ == "__main__":
    main()