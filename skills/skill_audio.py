import threading

_lock = threading.Lock()
_saved_volumes: dict[int, float] = {}
DUCK_LEVEL = 0.20  # Снижаем громкость музыки/браузера до 20% во время речи


def duck(level: float = DUCK_LEVEL):
    """Приглушает все аудио-сессии Windows, кроме самого Джарвиса (python.exe)."""
    with _lock:
        # Если звук уже приглушен — не перезаписываем исходные уровни громкости
        if _saved_volumes:
            return
        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume

            comtypes.CoInitialize()
            sessions = AudioUtilities.GetAllSessions()
            for session in sessions:
                proc = session.Process
                if not proc:
                    continue
                proc_name = proc.name().lower()
                # Не приглушаем самого Джарвиса
                if proc_name in ("python.exe", "pythonw.exe"):
                    continue
                vol = session._ctl.QueryInterface(ISimpleAudioVolume)
                cur_vol = vol.GetMasterVolume()
                if cur_vol > level:
                    _saved_volumes[proc.pid] = cur_vol
                    vol.SetMasterVolume(level, None)
        except Exception:
            pass


def unduck():
    """Возвращает исходную громкость всем приглушенным приложениям."""
    with _lock:
        if not _saved_volumes:
            return
        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume

            comtypes.CoInitialize()
            sessions = AudioUtilities.GetAllSessions()
            for session in sessions:
                proc = session.Process
                if proc and proc.pid in _saved_volumes:
                    vol = session._ctl.QueryInterface(ISimpleAudioVolume)
                    vol.SetMasterVolume(_saved_volumes[proc.pid], None)
        except Exception:
            pass
        finally:
            _saved_volumes.clear()