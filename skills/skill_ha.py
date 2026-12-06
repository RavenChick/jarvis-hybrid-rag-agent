import json
import urllib.request
import wiki_agent


def get_ha_config() -> tuple[str, str]:
    cfg = wiki_agent.ensure_providers_config()
    ha = cfg.get("home_assistant", {})
    return ha.get("url", "").rstrip("/"), ha.get("token", "")


def call_ha_service(domain: str, service: str, entity_id: str | list, extra_data: dict | None = None) -> tuple[bool, str]:
    """Вызывает конкретный сервис Home Assistant (например, switch.turn_on или light.turn_off)."""
    ha_url, ha_token = get_ha_config()
    if not ha_url or not ha_token or "ВСТАВЬ" in ha_token:
        return False, "Токен Хоум Ассистент не настроен в providers.json."

    url = f"{ha_url}/api/services/{domain}/{service}"
    payload = {"entity_id": entity_id}
    if extra_data:
        payload.update(extra_data)

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return (resp.status == 200), ""
    except Exception as e:
        print(f"[!] Ошибка вызова сервиса HA ({domain}.{service} -> {entity_id}): {e}")
        return False, "Ошибка связи с сервером умного дома."


def call_ha_assist(command_text: str) -> str:
    """Отправляет свободную голосовую команду в конвейер Assist Home Assistant."""
    ha_url, ha_token = get_ha_config()
    if not ha_url or not ha_token or "ВСТАВЬ" in ha_token:
        return "Токен Хоум Ассистент не прописан."

    url = f"{ha_url}/api/conversation/process"
    payload = {"text": command_text, "language": "ru"}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            speech = data.get("response", {}).get("speech", {}).get("plain", {}).get("speech", "")
            return speech or "Выполнено."
    except Exception as e:
        print(f"[!] Ошибка связи с Home Assistant Assist API: {e}")
        return "Не удалось связаться с сервером Хоум Ассистент."
call_service = call_ha_service
call_assist = call_ha_assist
# === DIRECT SENSOR QUERIES ===

def _decl(n, forms):
    n = abs(int(n))
    if 11 <= n % 100 <= 19: return forms[2]
    r = n % 10
    return forms[0] if r == 1 else (forms[1] if 2 <= r <= 4 else forms[2])
def _deg(val):
    n = round(float(val))
    pref = "минус " if n < 0 else ""
    return f"{pref}{abs(n)} {_decl(n, ('градус', 'градуса', 'градусов'))}"
def _pct(val):
    n = round(float(val))
    return f"{n} {_decl(n, ('процент', 'процента', 'процентов'))}"
def get_ha_state(entity_id: str) -> dict | None:
    ha_url, ha_token = get_ha_config()
    if not ha_url or not ha_token: return None
    req = urllib.request.Request(f"{ha_url}/api/states/{entity_id}", headers={"Authorization": f"Bearer {ha_token}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"[!] HA state err ({entity_id}): {e}")
        return None

_W_MAP = {"cloudy": "облачно", "partlycloudy": "переменная облачность", "sunny": "ясно", "clear-night": "ясно",
          "rainy": "дождь", "pouring": "ливень", "snowy": "снег", "snowy-rainy": "снег с дождём", "fog": "туман", "windy": "ветрено"}
def _num(eid, attr=None):
    st = get_ha_state(eid)
    if not st: return None
    v = st.get("attributes", {}).get(attr) if attr else st.get("state")
    try: return float(v)
    except Exception: return None
def _volt(v):
    n = int(round(v))
    return f"{n} {_decl(n, ('вольт', 'вольта', 'вольт'))}"

def run_query(qid: str) -> str:
    if qid == "climate_living":
        t, h = _num("sensor.unknown_temperatura"), _num("sensor.unknown_vlazhnost")
        return f"В гостиной {_deg(t)}, влажность {_pct(h)}, сэр." if None not in (t, h) else "Датчик в гостиной недоступен, сэр."
    if qid == "climate_bedroom":
        t, h = _num("sensor.hobeian_zg_227zl_climate_temperatura"), _num("sensor.hobeian_zg_227zl_climate_vlazhnost")
        return f"В спальне {_deg(t)}, влажность {_pct(h)}, сэр." if None not in (t, h) else "Датчик в спальне недоступен, сэр."
    if qid == "climate_home":
        tl, hl = _num("sensor.unknown_temperatura"), _num("sensor.unknown_vlazhnost")
        tb, hb = _num("sensor.hobeian_zg_227zl_climate_temperatura"), _num("sensor.hobeian_zg_227zl_climate_vlazhnost")
        parts = []
        if tl is not None: parts.append(f"в гостиной {_deg(tl)}" + (f" и {_pct(hl)}" if hl is not None else ""))
        if tb is not None: parts.append(f"в спальне {_deg(tb)}" + (f" и {_pct(hb)}" if hb is not None else ""))
        return ("Сейчас " + ", ".join(parts) + ", сэр.") if parts else "Датчики климата недоступны, сэр."
    if qid == "weather_outside":
        w = get_ha_state("weather.nizhny_novgorod") or {}
        cond = _W_MAP.get(w.get("state", ""), "")
        t = _num("weather.nizhny_novgorod", "temperature")
        rf = _num("sensor.home_assistant_realfeel_temperature")
        if t is None: t = rf
        if t is None: return "Данные о погоде недоступны, сэр."
        s = f"На улице {cond + ', ' if cond else ''}{_deg(t)}"
        if rf is not None and round(rf) != round(t): s += f", ощущается как {_deg(rf)}"
        return s + ", сэр."
    if qid == "kettle_temp":
        t = _num("sensor.kettle_pwk_1725cgld_temperature")
        pw = (get_ha_state("switch.kettle_pwk_1725cgld_power") or {}).get("state") == "on"
        return f"В чайнике {_deg(t)}, нагрев {'включён' if pw else 'выключен'}, сэр." if t is not None else "Чайник не отвечает, сэр."
    if qid == "home_report":
        tl, tb, hl = _num("sensor.unknown_temperatura"), _num("sensor.hobeian_zg_227zl_climate_temperatura"), _num("sensor.unknown_vlazhnost")
        tr, tu = _num("sensor.xiaomi_redmi_router_ax6s_temperature"), _num("sensor.ippon_ups_temperature")
        p1 = f"В гостиной {_deg(tl)}, в спальне {_deg(tb)}, влажность {_pct(hl)}." if None not in (tl, tb, hl) else ""
        p2 = f"Роутер {_deg(tr)}, ИБП {_deg(tu)}." if None not in (tr, tu) else ""
        return f"{p1} {p2} Всё в норме, сэр.".strip() if (p1 or p2) else "Не удалось собрать отчёт по дому, сэр."
    if qid == "ups_status":
        sd = ((get_ha_state("sensor.ippon_status_data") or {}).get("state") or "").upper()
        st = ((get_ha_state("sensor.ippon_status") or {}).get("state") or "").lower()
        ch, ld, vin, tu, vb = _num("sensor.ibp_zariad_akkumuliatora"), _num("sensor.ippon_load"), _num("sensor.ippon_input_voltage"), _num("sensor.ippon_ups_temperature"), _num("sensor.ippon_battery_voltage")
        if not sd and not st and ch is None: return "Датчики ИБП недоступны, сэр."
        ob = ("OB" in sd) or ("battery" in st) or ("discharg" in st)
        mode = "работает от батареи" if ob else ("работает от сети и заряжается" if "CHRG" in sd or "charg" in st else "работает от сети")
        p = [f"ИБП {mode}"]
        if not ob and vin is not None: p.append(f"вход {_volt(vin)}")
        elif ob and vb is not None: p.append(f"аккумулятор {vb:.1f} вольта")
        if ch is not None: p.append(f"заряд {_pct(ch)}")
        if ld is not None: p.append(f"нагрузка {_pct(ld)}")
        if tu is not None: p.append(f"температура {_deg(tu)}")
        return ", ".join(p) + ", сэр."
    return "Неизвестный запрос к умному дому."

# === QUERY MATCHER ===
def match_query(norm: str) -> str | None:
    if any(v in norm for v in ("включ", "выключ", "постав", "установ", "сдела", "нагре", "откро", "закро")):
        return None
    if any(w in norm for w in ("ибп", "бесперебой", "юпс", "ippon", "ups")) or ("напряжен" in norm and any(w in norm for w in ("сет", "розетк", "дом", "вольт", "вход", "какое", "сколько"))):
        return "ups_status"
    if any(w in norm for w in ("отчет по дому", "отчёт по дому", "статус дома", "статус систем", "сводка по дому", "как там дом")):
        return "home_report"
    if "погод" in norm and not any(w in norm for w in ("завтра", "недел", "выходн")):
        return "weather_outside"
    if "чайник" in norm and any(w in norm for w in ("температур", "градус", "горяч", "тепл", "тёпл", "остыл", "вод")):
        return "kettle_temp"
    if any(w in norm for w in ("температур", "градус", "влажност", "климат")):
        if any(w in norm for w in ("гостин", "зал")): return "climate_living"
        if "спальн" in norm: return "climate_bedroom"
        if any(w in norm for w in ("улиц", "за окн", "двор")): return "weather_outside"
        if any(w in norm for w in ("дом", "квартир", "комнат")): return "climate_home"
    return None

# === DYNAMIC HA COMMANDS ===
import re as _re
_TENS = {"двадцать":20,"двадцати":20,"тридцать":30,"тридцати":30,"сорок":40,"сорока":40,
         "пятьдесят":50,"пятидесяти":50,"шестьдесят":60,"шестидесяти":60,"семьдесят":70,"семидесяти":70,
         "восемьдесят":80,"восьмидесяти":80,"девяносто":90,"девяноста":90,"сто":100,"ста":100}
_ONES = {"один":1,"одного":1,"два":2,"двух":2,"три":3,"трех":3,"трёх":3,"четыре":4,"четырех":4,"четырёх":4,
         "пять":5,"пяти":5,"шесть":6,"шести":6,"семь":7,"семи":7,"восемь":8,"восьми":8,"девять":9,"девяти":9}
def _extract_temp(norm: str) -> int | None:
    m_num = _re.search(r"\b(\d{2,3})\b", norm)
    if m_num: return int(m_num.group(1))
    ws = norm.split()
    for i, w in enumerate(ws):
        if w in _TENS:
            val = _TENS[w]
            if val < 100 and i + 1 < len(ws) and ws[i + 1] in _ONES: val += _ONES[ws[i + 1]]
            return val
    return None
def try_dynamic_command(norm: str) -> str | None:
    if "чайник" not in norm or any(q in norm for q in ("какая", "сколько")): return None
    if not any(v in norm for v in ("постав", "нагре", "подогре", "включ", "сдела", "градус", " до ", " на ")): return None
    temp = _extract_temp(norm)
    if temp is None or temp < 15 or temp > 100: return None
    if temp < 30: return "Нижний предел нагрева чайника — 30 градусов, сэр."
    eid = "water_heater.kettle_pwk_1725cgld_water_heater"
    ok1, err1 = call_ha_service("water_heater", "set_temperature", eid, {"temperature": temp})
    ok2, err2 = call_ha_service("water_heater", "turn_on", eid)
    if not (ok1 and ok2): return err1 or err2 or "Не удалось выставить температуру чайника, сэр."
    return f"Ставлю чайник на {_deg(temp)}, сэр."
_ups_wd = False
def start_ups_watchdog(speak_fn, stop_fn=None, interval=12):
    global _ups_wd
    if _ups_wd: return
    _ups_wd = True
    import threading, time
    def read():
        u = ((get_ha_state("sensor.ippon_status_data") or {}).get("state") or "").upper()
        if "OB" in u: return True, _num("sensor.ibp_zariad_akkumuliatora")
        if "OL" in u: return False, _num("sensor.ibp_zariad_akkumuliatora")
        return None, None
    def loop():
        prev, _ = read(); low = crit = False
        st0 = ("OB/батарея" if prev else "OL/сеть") if prev is not None else "нет данных"
        print(f"[⚡ UPS Watchdog] Активен ({interval}с, старт: {st0}).")
        while not (stop_fn and stop_fn()):
            for _ in range(interval):
                if stop_fn and stop_fn(): return
                time.sleep(1)
            try:
                ob, ch = read()
                if ob is None: continue
                if prev is None: prev = ob; continue
                if ob and not prev:
                    time.sleep(2); ob2, ch2 = read()
                    if not ob2: continue
                    prev, low, crit = True, False, False
                    speak_fn("Внимание, сэр. Пропало электричество, ИБП перешёл на батарею." + (f" Заряд {_pct(ch2)}." if ch2 is not None else ""))
                elif not ob and prev:
                    prev = low = crit = False
                    speak_fn("Электричество восстановлено, сэр. ИБП снова работает от сети" + (f", заряд {_pct(ch)}." if ch is not None else "."))
                elif ob and ch is not None:
                    if ch <= 15 and not crit:
                        crit = low = True; speak_fn(f"Критически низкий заряд ИБП — {_pct(ch)}. Пора выключать компьютер, сэр.")
                    elif ch <= 30 and not low:
                        low = True; speak_fn(f"Внимание, сэр. Заряд ИБП снизился до {_pct(ch)}, рекомендую сохранить работу.")
            except Exception as e: print(f"[⚡ UPS Watchdog err]: {e}")
    threading.Thread(target=loop, name="UPS_Watchdog", daemon=True).start()
