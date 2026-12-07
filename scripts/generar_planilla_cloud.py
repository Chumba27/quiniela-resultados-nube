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
from PIL import Image, ImageDraw, ImageFont

AR_TZ = ZoneInfo("America/Argentina/Buenos_Aires")
BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "templates"
FONTS_DIR = BASE_DIR / "fonts"
OUT_DIR = BASE_DIR / "out"

QUESALIO_ENDPOINT = "https://production.quesalio.com/graphql"
QUESALIO_IDS = "25,24,23,38,28,39"

TURNO_LABELS = {
    "previa": "LA PREVIA 10:15",
    "primera": "LA PRIMERA 12:00",
    "matutina": "MATUTINA 15:00",
    "vespertina": "VESPERTINA 18:00",
    "nocturna": "NOCTURNA 21:00",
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


def ar_now() -> datetime.datetime:
    return datetime.datetime.now(AR_TZ)


def detect_turno(now_dt: datetime.datetime) -> str:
    mins = now_dt.hour * 60 + now_dt.minute
    if mins < 11 * 60 + 30:
        return "previa"
    if mins < 14 * 60 + 30:
        return "primera"
    if mins < 17 * 60 + 30:
        return "matutina"
    if mins < 20 * 60 + 30:
        return "vespertina"
    return "nocturna"


def get_from_quesalio(turno: str, date_iso: str) -> dict:
    res = {"ok": False, "values": {}, "error": ""}
    try:
        query = (
            f"query quinielas($ids: String, $date: String) {{\n"
            f"  {turno}(ids: $ids, date: $date) {{ city value }}\n"
            f"}}"
        )
        r = requests.post(
            QUESALIO_ENDPOINT,
            json={"query": query, "variables": {"ids": QUESALIO_IDS, "date": f"{date_iso}T00:00:00.000Z"}},
            timeout=20,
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
    res = {"ok": False, "values": {}, "error": ""}
    try:
        r = requests.get(
            "https://www.jugandoonline.com.ar/SorteosQuiniela3.aspx",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
        r.raise_for_status()
        html = r.text

        m_date = re.search(r'value="(\d{2}/\d{2}/\d{4})"[^>]*id="MainContent_txtFecha"', html, re.I)
        if not m_date:
            m_date = re.search(r'id="MainContent_txtFecha"[^>]*value="(\d{2}/\d{2}/\d{4})"', html, re.I)
        if not m_date:
            raise ValueError("No se encontró fecha en JugandoOnline")

        page_date = datetime.datetime.strptime(m_date.group(1), "%d/%m/%Y").strftime("%Y-%m-%d")
        if page_date != date_iso:
            res["error"] = f"Fecha de página ({page_date}) != {date_iso}"
            return res

        div_map = {
            "previa": "MainContent_DivLaPrevia",
            "primera": "MainContent_DivLaPrimera",
            "matutina": "MainContent_DivMatutina",
            "vespertina": "MainContent_DivVespertina",
            "nocturna": "MainContent_DivNocturna",
        }
        div_order = list(div_map.values())
        target_div = div_map[turno]
        start_idx = html.find(f'id="{target_div}"')
        if start_idx < 0:
            raise ValueError(f"No se encontró sección {target_div}")

        end_idx = len(html)
        pos = div_order.index(target_div)
        for next_div in div_order[pos + 1 :]:
            idx = html.find(f'id="{next_div}"', start_idx + 1)
            if idx > start_idx:
                end_idx = idx
                break

        section = html[start_idx:end_idx]
        class_to_city = {
            "Ciudad": "Ciudad",
            "ProvBsAs": "Provincia",
            "SantaFe": "Santa Fe",
            "Cordoba": "Córdoba",
            "EntreRios": "Entre Ríos",
            "Montevideo": "Montevideo",
        }

        pattern = re.compile(
            r'<div class="sorteos-enzo">\s*<div class="([^"]+)">[^<]+</div>\s*'
            r'<div class="col1 clearfix">\s*<div class="Pos cabeza">1</div>\s*'
            r'<div class="Num cabeza">\s*(\d{3,4})\s*</div>',
            re.I,
        )
        for cls, num in pattern.findall(section):
            if cls in class_to_city:
                res["values"][class_to_city[cls]] = num.strip().zfill(4)
        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def get_from_notitimba(turno: str, date_iso: str) -> dict:
    res = {"ok": False, "values": {}, "error": ""}
    try:
        sess = requests.Session()
        sess.headers.update({"User-Agent": "Mozilla/5.0"})
        sess.get("https://www.notitimba.com/lots/", timeout=20)
        r = sess.post(
            "https://www.notitimba.com/lots/cfms/aQsEq.php?v=1",
            headers={"Referer": "https://www.notitimba.com/lots/"},
            timeout=20,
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
    allow_single_source: bool = False,
) -> dict:
    draw_date = datetime.date.fromisoformat(date_iso)
    dow = draw_date.weekday()  # 0=Mon .. 5=Sat, 6=Sun
    mvd_expected = (dow <= 4 and turno in ("matutina", "nocturna")) or (dow == 5 and turno == "nocturna")

    sources = {
        "quesalio": get_from_quesalio(turno, date_iso),
        "notitimba": get_from_notitimba(turno, date_iso),
        "jugandoonline": get_from_jugandoonline(turno, date_iso),
    }

    active_count = 0
    for s_name, s_res in sources.items():
        if s_res["ok"]:
            active_count += 1
        else:
            print(f"SOURCE_WARN_{s_name}={s_res['error']}")
    print(f"ACTIVE_SOURCES={active_count}")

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

        if top_count >= 2 and not is_tie and (not suffix_conflict or len(votes4[top_val]) >= 2):
            resolved[city] = {"value": top_val, "detail": detail_str}
        elif len(votes4) > 1 or suffix_conflict:
            conflicts.append(f"{city} ({detail_str})")
        elif allow_single_source and len(votes4[top_val]) == 1:
            resolved[city] = {"value": top_val, "detail": detail_str}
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
        num_px = 64  # 48pt * 96 / 72
    else:
        template_path = TEMPLATES_DIR / "planilla_nb_sin_montevideo.jpg"
        rows = [
            ("Ciudad", 473.0),
            ("Provincia", 643.3),
            ("Santa Fe", 812.8),
            ("Córdoba", 983.7),
            ("Entre Ríos", 1153.3),
        ]
        num_px = 67  # 50pt * 96 / 72

    font_path = FONTS_DIR / "Montserrat-ExtraBold.ttf"
    turno_font = ImageFont.truetype(str(font_path), 37)  # 27.5pt * 96 / 72
    num_font = ImageFont.truetype(str(font_path), num_px)

    img = Image.open(template_path).convert("RGB")
    draw = ImageDraw.Draw(img)

    # Green pill center: x=[97..977] -> cx=537, y=[272..352] -> cy=312
    turno_text = f"{TURNO_LABELS[turno]}  •  {draw_date.strftime('%d/%m/%Y')}"
    draw.text((537, 314), turno_text, font=turno_font, fill=(0, 38, 18), anchor="mm")
    draw.text((537, 312), turno_text, font=turno_font, fill=(255, 255, 255), anchor="mm")

    # Elevated white badges center: x=[664..978] -> cx=821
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
    r = requests.post(webhook_url, json=payload, timeout=60, allow_redirects=True)
    r.raise_for_status()
    try:
        resp_json = r.json()
    except Exception:
        raise RuntimeError(f"Respuesta no-JSON del Web App de Google Drive: {r.text[:400]}")

    if not resp_json.get("ok"):
        raise RuntimeError(f"Error al subir a Google Drive: {json.dumps(resp_json, ensure_ascii=False)}")
    print(f"GDRIVE_UPLOAD_OK={json.dumps(resp_json, ensure_ascii=False)}")


def main() -> int:
    now = ar_now()
    turno = (os.environ.get("TURNO") or "auto").strip().lower()
    if turno == "auto":
        turno = detect_turno(now)
    if turno not in TURNO_LABELS:
        raise ValueError(f"Turno inválido: {turno}")

    fecha = (os.environ.get("FECHA") or "").strip() or now.strftime("%Y-%m-%d")
    retry_seconds = int(os.environ.get("RETRY_SECONDS") or "900")

    print(f"CLOUD_START fecha={fecha} turno={turno} now_ar={now.isoformat()}")

    max_attempts = 9
    max_no_results = 5
    max_mvd_only = 4

    mvd_missing_count = 0
    no_results_count = 0
    single_source_count = 0

    for attempt in range(1, max_attempts + 1):
        allow_mvd = mvd_missing_count >= (max_mvd_only - 1)
        allow_single = single_source_count >= 4

        result = resolve_consensus(
            turno=turno,
            date_iso=fecha,
            allow_missing_montevideo=allow_mvd,
            allow_single_source=allow_single,
        )
        status = result["status"]
        print(f"ATTEMPT={attempt} STATUS={status}")

        if status == "OK":
            out_file = render_image(turno, fecha, result["resolved"], result["has_montevideo"])
            print(f"OUTPUT_FILE={out_file}")
            for city, info in result["resolved"].items():
                print(f"{city}={info['value']} [{info['detail']}]")
            upload_to_drive(out_file, fecha)
            return 0

        if status == "INCOMPLETE_MONTEVIDEO":
            mvd_missing_count += 1
        elif status == "NO_RESULTS":
            no_results_count += 1
            if no_results_count >= max_no_results:
                print(f"Sin resultados publicados tras {no_results_count} intentos (posible feriado o sin sorteo).")
                return 0
        elif status == "CONFLICT":
            single_source_count = 0
            print(f"CONFLICTS={result['conflicts']}")
        elif status == "INCOMPLETE":
            print(f"MISSING={result['missing']} UNCONFIRMED={result['unconfirmed']}")
            if result["unconfirmed"]:
                single_source_count += 1

        if attempt < max_attempts:
            print(f"Esperando {retry_seconds}s para reintento {attempt + 1}...")
            time.sleep(retry_seconds)

    print("Se alcanzó el máximo de reintentos sin completar la planilla.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
