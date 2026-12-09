import base64
import datetime
import json
import os
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import urllib3
from PIL import Image, ImageDraw, ImageFont

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

AR_TZ = ZoneInfo("America/Argentina/Buenos_Aires")
BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "templates"
FONTS_DIR = BASE_DIR / "fonts"
OUT_DIR = BASE_DIR / "out"

QUESALIO_ENDPOINT = "https://production.quesalio.com/graphql"
QUESALIO_IDS = "25,24,23,38,28,39"
LOTBA_ENDPOINT = "https://quiniela.loteriadelaciudad.gob.ar/includes/resultados-data.php"

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; EZE-LAR-Cloud/1.0)",
    "Accept-Language": "es-AR,es;q=0.9",
}

TURNO_LABELS = {
    "previa": "LA PREVIA 10:15",
    "primera": "LA PRIMERA 12:00",
    "matutina": "MATUTINA 15:00",
    "vespertina": "VESPERTINA 18:00",
    "nocturna": "NOCTURNA 21:00",
}

MIN_DRAW_MINUTES = {
    "previa": 10 * 60 + 20,
    "primera": 12 * 60 + 5,
    "matutina": 15 * 60 + 5,
    "vespertina": 18 * 60 + 5,
    "nocturna": 21 * 60 + 5,
}

FIXED_HOLIDAYS_MMDD = {"01-01", "05-01", "12-08", "12-25"}
SPECIFIC_HOLIDAYS_ISO = {
    "2026-12-08",
    "2026-12-25",
    "2027-01-01",
    "2027-03-24",
    "2027-04-02",
    "2027-05-01",
    "2027-05-25",
    "2027-07-09",
    "2027-12-08",
    "2027-12-25",
}

CORE_CITIES = ["Ciudad", "Provincia", "Santa Fe", "Córdoba", "Entre Ríos"]
ALL_CITIES = CORE_CITIES + ["Montevideo"]

SPANISH_MONTHS = {
    1: "enero",
    2: "febrero",
    3: "marzo",
    4: "abril",
    5: "mayo",
    6: "junio",
    7: "julio",
    8: "agosto",
    9: "septiembre",
    10: "octubre",
    11: "noviembre",
    12: "diciembre",
}


def log(msg: str) -> None:
    print(msg, flush=True)


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)


def ar_now() -> datetime.datetime:
    return datetime.datetime.now(AR_TZ)


def is_no_quiniela_day(date_iso: str) -> bool:
    dt = datetime.date.fromisoformat(date_iso)
    if dt.weekday() == 6:  # Domingo
        return True
    if date_iso[5:10] in FIXED_HOLIDAYS_MMDD:
        return True
    if date_iso in SPECIFIC_HOLIDAYS_ISO:
        return True
    return False


def detect_turno_and_date(now_dt: datetime.datetime) -> tuple[str, str]:
    if now_dt.hour < 7:
        prev_day = (now_dt - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        return "nocturna", prev_day

    today_iso = now_dt.strftime("%Y-%m-%d")
    mins = now_dt.hour * 60 + now_dt.minute
    if mins < 12 * 60 + 5:
        return "previa", today_iso
    if mins < 15 * 60 + 5:
        return "primera", today_iso
    if mins < 18 * 60 + 5:
        return "matutina", today_iso
    if mins < 21 * 60 + 5:
        return "vespertina", today_iso
    return "nocturna", today_iso


def request_with_ssl_fallback(
    method: str,
    url: str,
    session: requests.Session | None = None,
    **kwargs,
) -> requests.Response:
    client = session or requests
    kwargs.setdefault("timeout", 20)
    try:
        return client.request(method, url, **kwargs)
    except requests.exceptions.SSLError:
        kwargs["verify"] = False
        return client.request(method, url, **kwargs)


def get_from_lotba(turno: str, date_iso: str) -> dict:
    res = {"ok": False, "values": {}, "error": ""}
    try:
        r = request_with_ssl_fallback("GET", LOTBA_ENDPOINT, headers=HTTP_HEADERS)
        r.raise_for_status()
        m = re.search(r"window\.RESULTADOS_DATA\s*=\s*(\[[\s\S]*?\]);", r.text)
        if not m:
            raise ValueError("No se encontró window.RESULTADOS_DATA en LOTBA")

        arr = json.loads(m.group(1))
        target_fecha = datetime.date.fromisoformat(date_iso).strftime("%d/%m/%Y")
        turno_to_mod = {
            "previa": "PREV",
            "primera": "PRIM",
            "matutina": "MATU",
            "vespertina": "VESP",
            "nocturna": "NOCT",
        }
        target_mod = turno_to_mod[turno]
        juris_to_city = {
            "51": "Ciudad",
            "53": "Provincia",
            "72": "Santa Fe",
            "55": "Córdoba",
            "59": "Entre Ríos",
            "0": "Montevideo",
        }

        for item in arr:
            if item.get("fecha") != target_fecha:
                continue
            if str(item.get("modalidad", "")).upper() != target_mod:
                continue
            juris = item.get("jurisdicciones") or {}
            if not isinstance(juris, dict):
                continue
            for j_id, city in juris_to_city.items():
                j_obj = juris.get(j_id)
                if not isinstance(j_obj, dict):
                    continue
                nums = j_obj.get("numeros") or []
                if not nums:
                    continue
                nums_sorted = sorted(nums, key=lambda x: int(x.get("pos", 99)))
                cabeza = str(nums_sorted[0].get("val", "")).strip()
                if re.fullmatch(r"\d{3,4}", cabeza):
                    res["values"][city] = cabeza.zfill(4)

        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def get_from_quesalio(turno: str, date_iso: str) -> dict:
    res = {"ok": False, "values": {}, "error": ""}
    try:
        query = (
            f"query quinielas($ids: String, $date: String) {{\n"
            f"  {turno}(ids: $ids, date: $date) {{ city value }}\n"
            f"}}"
        )
        r = request_with_ssl_fallback(
            "POST",
            QUESALIO_ENDPOINT,
            headers=HTTP_HEADERS,
            json={"query": query, "variables": {"ids": QUESALIO_IDS, "date": f"{date_iso}T00:00:00.000Z"}},
        )
        r.raise_for_status()
        items = r.json().get("data", {}).get(turno) or []
        for item in items:
            city = item.get("city")
            val = (item.get("value") or "").strip()
            if city and re.fullmatch(r"\d{3,4}", val):
                if city != "Montevideo" and len(val) < 4:
                    val = val.zfill(4)
                res["values"][city] = val
        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def get_from_jugandoonline(turno: str, date_iso: str) -> dict:
    """
    Usa rHome.aspx como filtro obligatorio porque muestra '----' en turnos aún no sorteados y feriados
    (a diferencia de SorteosQuiniela3.aspx, que cambia MainContent_txtFecha a hoy pero mantiene números viejos).
    Solo usa SorteosQuiniela3.aspx para obtener la 4ta cifra de Montevideo cuando las 3 últimas cifras coinciden.
    """
    res = {"ok": False, "values": {}, "error": ""}
    try:
        r = request_with_ssl_fallback("GET", "https://www.jugandoonline.com.ar/rHome.aspx", headers=HTTP_HEADERS)
        r.raise_for_status()
        home_html = r.text

        m_lbl = re.search(
            r'id="MainContent_lblFecha"[^>]*>\s*Sorteos\s+del\s+(?:[A-Za-zÁÉÍÓÚáéíóúñÑ]+\s+)?(\d{1,2})\s+de\s+([A-Za-zÁÉÍÓÚáéíóúñÑ]+)',
            home_html,
            re.I,
        )
        if not m_lbl:
            raise ValueError("No se encontró MainContent_lblFecha en rHome.aspx")

        dt = datetime.date.fromisoformat(date_iso)
        day_num = int(m_lbl.group(1))
        month_name = m_lbl.group(2).lower().replace("setiembre", "septiembre")
        expected_month = SPANISH_MONTHS[dt.month]
        if day_num != dt.day or month_name != expected_month:
            res["error"] = f"Fecha rHome ({day_num} de {month_name}) != {date_iso}"
            return res

        now_check = ar_now()
        is_today = date_iso == now_check.strftime("%Y-%m-%d")
        now_mins = now_check.hour * 60 + now_check.minute

        div_to_city = {
            "MainContent_CabezasHoyCiudadDiv": "Ciudad",
            "MainContent_CabezasHoyProvBsAsDiv": "Provincia",
            "MainContent_CabezasHoySantaFeDiv": "Santa Fe",
            "MainContent_CabezasHoyCordobaDiv": "Córdoba",
            "MainContent_CabezasHoyEntreRiosDiv": "Entre Ríos",
            "MainContent_CabezasHoyMontevideoDiv": "Montevideo",
        }
        t_label = {
            "previa": "Previa",
            "primera": "Primera",
            "matutina": "Matutina",
            "vespertina": "Vespertina",
            "nocturna": "Nocturna",
        }[turno]

        mvd_suffix3 = None
        for div_id, city in div_to_city.items():
            if city == "Montevideo" and is_today:
                if turno == "matutina" and now_mins < 15 * 60 + 5:
                    continue
                if turno == "nocturna" and now_mins < 21 * 60 + 5:
                    continue
            idx = home_html.find(f'id="{div_id}"')
            if idx < 0:
                continue
            chunk = home_html[idx : idx + 3500]
            m_val = re.search(
                rf">{t_label}</(?:span|a)>\s*<br\s*/?>\s*<(?:span|a)[^>]*>\s*(\d{{3,4}}|-+)\s*</(?:span|a)>",
                chunk,
                re.I,
            )
            if m_val:
                raw_val = m_val.group(1).strip()
                if re.fullmatch(r"\d{4}", raw_val):
                    res["values"][city] = raw_val
                elif re.fullmatch(r"\d{3}", raw_val):
                    if city == "Montevideo":
                        mvd_suffix3 = raw_val
                    else:
                        res["values"][city] = raw_val.zfill(4)

        if mvd_suffix3:
            try:
                r_sq = request_with_ssl_fallback(
                    "GET",
                    "https://www.jugandoonline.com.ar/SorteosQuiniela3.aspx",
                    headers=HTTP_HEADERS,
                )
                r_sq.raise_for_status()
                div_map = {"matutina": "MainContent_DivMatutina", "nocturna": "MainContent_DivNocturna"}
                t_div = div_map.get(turno)
                if t_div:
                    s_idx = r_sq.text.find(f'id="{t_div}"')
                    if s_idx >= 0:
                        sub = r_sq.text[s_idx : s_idx + 25000]
                        m_mvd4 = re.search(
                            r'<div class="sorteos-enzo">\s*<div class="Montevideo">[^<]+</div>\s*'
                            r'<div class="col1 clearfix">\s*<div class="Pos cabeza">1</div>\s*'
                            r'<div class="Num cabeza">\s*(\d{4})\s*</div>',
                            sub,
                            re.I,
                        )
                        if m_mvd4 and m_mvd4.group(1).endswith(mvd_suffix3):
                            res["values"]["Montevideo"] = m_mvd4.group(1)
                        else:
                            res["values"]["Montevideo"] = mvd_suffix3
            except Exception:
                res["values"]["Montevideo"] = mvd_suffix3

        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def get_from_notitimba(turno: str, date_iso: str) -> dict:
    res = {"ok": False, "values": {}, "error": ""}
    try:
        sess = requests.Session()
        sess.headers.update(HTTP_HEADERS)
        request_with_ssl_fallback("GET", "https://www.notitimba.com/lots/", session=sess)
        r = request_with_ssl_fallback(
            "POST",
            "https://www.notitimba.com/lots/cfms/aQsEq.php?v=1",
            session=sess,
            headers={"Referer": "https://www.notitimba.com/lots/"},
        )
        r.raise_for_status()
        raw = r.content.decode("iso-8859-1", errors="replace")

        if f"prm('{date_iso}'" not in raw:
            dt = datetime.date.fromisoformat(date_iso)
            expected_header = f"{dt.day} de {SPANISH_MONTHS[dt.month]} de {dt.year}"
            if expected_header not in raw:
                res["error"] = f"Fecha de NotiTimba no coincide con {date_iso}"
                return res

        col_map = {"previa": 0, "primera": 1, "matutina": 2, "vespertina": 3, "nocturna": 4}
        row_to_city = {
            0: ("Ciudad", r"La Ciudad"),
            1: ("Provincia", r"La Provincia"),
            2: ("Santa Fe", r"Santa Fe"),
            3: ("Córdoba", r"C(?:ó|&oacute;)rdoba"),
            4: ("Entre Ríos", r"Entre R(?:í|&iacute;)os"),
        }
        target_col = col_map[turno]

        for row_idx, (city, city_pat) in row_to_city.items():
            m = re.search(rf"prm\('{date_iso}',\s*{row_idx},\s*{target_col}\)\">(\d{{3,4}})<", raw)
            if m:
                res["values"][city] = m.group(1).strip().zfill(4)
            else:
                rm = re.search(rf"<tr><th>{city_pat}(.*?)(?=<tr><th>|</table>)", raw, re.S | re.I)
                if rm:
                    cells = re.findall(r"<td><div[^>]*>([^<]*)</div>", rm.group(1), re.I)
                    if len(cells) > target_col:
                        cand = cells[target_col].strip()
                        if re.fullmatch(r"\d{3,4}", cand):
                            res["values"][city] = cand.zfill(4)

        if turno in ("matutina", "nocturna"):
            mvd_col = 3 if turno == "matutina" else 4
            m_mvd = re.search(rf"prm\('{date_iso}',\s*5,\s*{mvd_col}\)\">(\d{{3,4}})<", raw)
            if m_mvd:
                res["values"]["Montevideo"] = m_mvd.group(1).strip().zfill(4)
            else:
                rm = re.search(r"<tr><th>Montevideo(.*?)(?=<tr><th>|</table>)", raw, re.S | re.I)
                if rm:
                    cells = re.findall(r"<td><div[^>]*>([^<]*)</div>", rm.group(1), re.I)
                    if len(cells) > mvd_col:
                        cand = cells[mvd_col].strip()
                        if re.fullmatch(r"\d{3,4}", cand):
                            res["values"]["Montevideo"] = cand.zfill(4)

        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def resolve_consensus(
    turno: str,
    date_iso: str,
    allow_missing_montevideo: bool = False,
) -> dict:
    draw_date = datetime.date.fromisoformat(date_iso)
    dow = draw_date.weekday()  # 0=Mon .. 5=Sat, 6=Sun
    mvd_expected = (dow <= 4 and turno in ("matutina", "nocturna")) or (dow == 5 and turno == "nocturna")

    sources = {
        "lotba": get_from_lotba(turno, date_iso),
        "quesalio": get_from_quesalio(turno, date_iso),
        "notitimba": get_from_notitimba(turno, date_iso),
        "jugandoonline": get_from_jugandoonline(turno, date_iso),
    }

    active_count = 0
    for s_name, s_res in sources.items():
        if s_res["ok"]:
            active_count += 1
            log(f"SOURCE_OK_{s_name}={s_res['values']}")
        else:
            log(f"SOURCE_WARN_{s_name}={s_res['error']}")
    log(f"ACTIVE_SOURCES={active_count}")

    resolved = {}
    conflicts = []
    unconfirmed = []
    missing_core = []
    any_number = False

    for city in ALL_CITIES:
        votes4 = {}
        suffix_votes = []
        detail_parts = []
        for s_name, s_res in sources.items():
            val = s_res["values"].get(city)
            if val:
                any_number = True
                detail_parts.append(f"{s_name}={val}")
                if re.fullmatch(r"\d{4}", val):
                    votes4.setdefault(val, []).append(s_name)
                elif city == "Montevideo" and re.fullmatch(r"\d{3}", val):
                    suffix_votes.append((s_name, val))
            else:
                detail_parts.append(f"{s_name}=-")

        detail_str = ", ".join(detail_parts)
        if not votes4 and not suffix_votes:
            if city != "Montevideo":
                missing_core.append(city)
            continue

        if not votes4:
            unconfirmed.append(f"{city} ({detail_str})")
            continue

        effective_counts = {}
        for k, voters in votes4.items():
            cnt = len(voters)
            for _, suf in suffix_votes:
                if k.endswith(suf):
                    cnt += 1
            effective_counts[k] = cnt

        sorted_items = sorted(effective_counts.items(), key=lambda kv: kv[1], reverse=True)
        top_val, top_count = sorted_items[0]
        is_tie = len(sorted_items) > 1 and sorted_items[1][1] == top_count
        suffix_conflict = any(not top_val.endswith(suf) for _, suf in suffix_votes)

        # Regla estricta: SIEMPRE se exigen al menos 2 fuentes coincidentes (jamás fuente única).
        if top_count >= 2 and not is_tie and (not suffix_conflict or len(votes4[top_val]) >= 2):
            resolved[city] = {"value": top_val, "detail": detail_str}
        elif len(votes4) > 1 or suffix_conflict:
            conflicts.append(f"{city} ({detail_str})")
        else:
            unconfirmed.append(f"{city} ({detail_str})")
            if city != "Montevideo":
                missing_core.append(city)

    if not any_number:
        return {"status": "NO_RESULTS"}
    if conflicts:
        return {"status": "CONFLICT", "conflicts": conflicts}
    if missing_core:
        return {"status": "INCOMPLETE", "missing": missing_core, "unconfirmed": unconfirmed}

    has_mvd = "Montevideo" in resolved
    if mvd_expected and not has_mvd and not allow_missing_montevideo:
        return {"status": "INCOMPLETE_MONTEVIDEO"}

    return {"status": "OK", "resolved": resolved, "has_montevideo": has_mvd}


def render_image(turno: str, date_iso: str, resolved: dict, has_mvd: bool) -> Path:
    draw_date = datetime.date.fromisoformat(date_iso)
    if has_mvd:
        template_path = TEMPLATES_DIR / "planilla_nb_con_montevideo.jpg"
        rows = [
            ("Ciudad", 450.0),
            ("Provincia", 594.4),
            ("Santa Fe", 738.1),
            ("Córdoba", 881.9),
            ("Entre Ríos", 1025.6),
            ("Montevideo", 1170.0),
        ]
        num_px = 64
    else:
        template_path = TEMPLATES_DIR / "planilla_nb_sin_montevideo.jpg"
        rows = [
            ("Ciudad", 473.0),
            ("Provincia", 643.3),
            ("Santa Fe", 812.8),
            ("Córdoba", 983.7),
            ("Entre Ríos", 1153.3),
        ]
        num_px = 67

    font_path = FONTS_DIR / "Montserrat-ExtraBold.ttf"
    turno_font = ImageFont.truetype(str(font_path), 37)
    num_font = ImageFont.truetype(str(font_path), num_px)

    img = Image.open(template_path).convert("RGB")
    draw = ImageDraw.Draw(img)

    turno_text = f"{TURNO_LABELS[turno]}  •  {draw_date.strftime('%d/%m/%Y')}"
    draw.text((537, 314), turno_text, font=turno_font, fill=(0, 38, 18), anchor="mm")
    draw.text((537, 312), turno_text, font=turno_font, fill=(255, 255, 255), anchor="mm")

    for city, cy in rows:
        val = resolved[city]["value"]
        draw.text((821, cy + 2), val, font=num_font, fill=(0, 34, 82), anchor="mm")

    day_dir = OUT_DIR / date_iso
    day_dir.mkdir(parents=True, exist_ok=True)
    out_file = day_dir / f"{date_iso}_{turno}.jpg"
    img.save(out_file, "JPEG", quality=95)
    return out_file


def upload_to_drive(out_file: Path, date_iso: str) -> None:
    webhook_url = os.environ.get("GDRIVE_WEBHOOK_URL", "").strip()
    webhook_secret = os.environ.get("GDRIVE_WEBHOOK_SECRET", "").strip()
    if not webhook_url or not webhook_secret:
        raise RuntimeError("Faltan GDRIVE_WEBHOOK_URL o GDRIVE_WEBHOOK_SECRET en Secrets.")

    b64 = base64.b64encode(out_file.read_bytes()).decode("ascii")
    payload = {
        "secret": webhook_secret,
        "date": date_iso,
        "filename": out_file.name,
        "content_b64": b64,
        "retention_days": 10,
    }
    log(f"Subiendo {out_file.name} ({len(b64)} bytes b64) a Google Drive...")
    r = requests.post(webhook_url, json=payload, timeout=60, allow_redirects=True)
    r.raise_for_status()
    try:
        resp_json = r.json()
    except Exception:
        raise RuntimeError(f"Respuesta no-JSON del Web App de Google Drive: {r.text[:400]}")

    if not resp_json.get("ok"):
        raise RuntimeError(f"Error al subir a Google Drive: {json.dumps(resp_json, ensure_ascii=False)}")
    log(f"GDRIVE_UPLOAD_OK={json.dumps(resp_json, ensure_ascii=False)}")


def main() -> int:
    now = ar_now()
    raw_turno = (os.environ.get("TURNO") or "auto").strip().lower()
    raw_fecha = (os.environ.get("FECHA") or "").strip()

    auto_turno, auto_fecha = detect_turno_and_date(now)
    turno = auto_turno if raw_turno == "auto" else raw_turno
    fecha = raw_fecha or auto_fecha

    if turno not in TURNO_LABELS:
        raise ValueError(f"Turno inválido: {turno}")

    retry_seconds = int(os.environ.get("RETRY_SECONDS") or "900")
    log(f"CLOUD_START fecha={fecha} turno={turno} now_ar={now.isoformat()}")

    if is_no_quiniela_day(fecha):
        log(f"STATUS=HOLIDAY_NO_DRAW fecha={fecha} (domingo o feriado nacional sin Quiniela).")
        return 0

    if fecha == now.strftime("%Y-%m-%d"):
        curr_mins = now.hour * 60 + now.minute
        if curr_mins < MIN_DRAW_MINUTES[turno]:
            log(f"STATUS=TOO_EARLY_FOR_DRAW turno={turno} now_ar={now.strftime('%H:%M')} (aún no sorteó).")
            return 0

    max_attempts = 9
    max_no_results = 5
    max_mvd_only = 4

    mvd_missing_count = 0
    no_results_count = 0

    for attempt in range(1, max_attempts + 1):
        allow_mvd = mvd_missing_count >= (max_mvd_only - 1)

        result = resolve_consensus(
            turno=turno,
            date_iso=fecha,
            allow_missing_montevideo=allow_mvd,
        )
        status = result["status"]
        log(f"ATTEMPT={attempt} STATUS={status}")

        if status == "OK":
            out_file = render_image(turno, fecha, result["resolved"], result["has_montevideo"])
            log(f"OUTPUT_FILE={out_file}")
            for city, info in result["resolved"].items():
                log(f"{city}={info['value']} [{info['detail']}]")
            upload_to_drive(out_file, fecha)
            return 0

        if status == "INCOMPLETE_MONTEVIDEO":
            mvd_missing_count += 1
        elif status == "NO_RESULTS":
            no_results_count += 1
            if no_results_count >= max_no_results:
                log(f"Sin resultados publicados tras {no_results_count} intentos (posible feriado o sin sorteo).")
                return 0
        elif status == "CONFLICT":
            log(f"CONFLICTS={result['conflicts']}")
        elif status == "INCOMPLETE":
            log(f"MISSING={result['missing']} UNCONFIRMED={result['unconfirmed']}")

        if attempt < max_attempts:
            log(f"Esperando {retry_seconds}s para reintento {attempt + 1}...")
            time.sleep(retry_seconds)

    log("Se alcanzó el máximo de reintentos sin completar la planilla (menos de 2 fuentes coincidentes).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
