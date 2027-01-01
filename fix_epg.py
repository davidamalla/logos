import gzip
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

EPG_URLS = [
    u.strip()
    for u in re.split(r"[\s,]+", os.environ["EPG_URLS"])
    if u.strip().startswith(("http://", "https://"))
]
CHANNELS_FILE = "canales.txt"
SELF_OUTPUT_RE = re.compile(
    r"davidamalla/logos/.+/(epg|miEPG)\.xml(\.gz)?$",
    re.IGNORECASE,
)
GENERIC_TITLES = {
    "cine",
    "película",
    "pelicula",
    "pendiente",
    "programa pendiente de programación",
    "programación pendiente de información",
    "sin información",
    "",
}

def load_allowed_channels(path: str) -> dict[str, str]:
    allowed: dict[str, str] = {}
    if not os.path.exists(path):
        return allowed
    with open(path, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(",", 1)
            cid = parts[0].strip()
            display = parts[1].strip() if len(parts) > 1 and parts[1].strip() else cid
            if cid:
                allowed[cid.lower()] = display
    return allowed

def download_xml(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    if url.lower().endswith(".gz") or data[:2] == b"\x1f\x8b":
        return gzip.decompress(data)
    return data

def parse_xmltv_ts(ts: str) -> int:
    m = re.match(r"^(\d{14})\s*([+-]\d{4})?$", ts.strip())
    if not m:
        return 0
    dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    offset = 0
    if m.group(2):
        sign = 1 if m.group(2)[0] == "+" else -1
        hh = int(m.group(2)[1:3])
        mm = int(m.group(2)[3:5])
        offset = sign * (hh * 3600 + mm * 60)
    return int(dt.timestamp()) - offset

def format_xmltv_ts(ts: int, tz_str: str = "+0100") -> str:
    sign = 1 if tz_str[0] == "+" else -1
    hh = int(tz_str[1:3])
    mm = int(tz_str[3:5])
    tz = timezone(timedelta(seconds=sign * (hh * 3600 + mm * 60)))
    return datetime.fromtimestamp(ts, tz=tz).strftime("%Y%m%d%H%M%S ") + tz_str

def extract_tz(ts_str: str) -> str:
    m = re.search(r"([+-]\d{4})$", ts_str.strip())
    return m.group(1) if m else "+0100"

def norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())

def clean_first_line(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    first = re.split(r"[\n\r]|(?:\.\s+)", text, maxsplit=1)[0].strip()
    return first[:90]

def normalize_programme(prog: ET.Element) -> None:
    titles = prog.findall("title")
    title_el = titles[0] if titles else ET.SubElement(prog, "title")
    current_title = (title_el.text or "").strip()
    low = current_title.lower()

    is_generic = (
        low in GENERIC_TITLES
        or low.startswith("cine ")
        or low.startswith("cine:")
        or low.startswith("película:")
        or low.startswith("pelicula:")
        or "pendiente" in low
    )

    if is_generic:
        sub_el = prog.find("sub-title")
        desc_el = prog.find("desc")
        replacement = ""
        if sub_el is not None and (sub_el.text or "").strip():
            replacement = (sub_el.text or "").strip()
        elif desc_el is not None and (desc_el.text or "").strip():
            replacement = clean_first_line(desc_el.text or "")
        if replacement:
            title_el.text = replacement

    if "lang" not in title_el.attrib:
        title_el.set("lang", "es")

    allowed = {"title", "sub-title", "desc", "category", "icon"}
    for child in list(prog):
        if child.tag not in allowed:
            prog.remove(child)

    for extra in titles[1:]:
        if extra in prog:
            prog.remove(extra)

def is_channel_placeholder(cid: str, title: str, duration_sec: int) -> bool:
    tk = norm_key(title)
    ck = norm_key(re.sub(r"\b(guide|tv|hd|fhd|sd|es)\b", "", cid, flags=re.I))
    if not tk:
        return True
    if tk in {norm_key(cid), ck, ck + "tv"} and duration_sec >= 7200:
        return True
    return False

def quality_score(prog: ET.Element, cid: str, duration_sec: int) -> tuple:
    title = (prog.findtext("title") or "").strip()
    desc = (prog.findtext("desc") or "").strip()
    placeholder = is_channel_placeholder(cid, title, duration_sec)
    has_episode_detail = ("·" in title) or bool(re.search(r"\bT\d+\s*E\d+\b", title))
    return (
        0 if placeholder else 1,
        1 if has_episode_detail else 0,
        1 if len(desc) >= 25 else 0,
        min(len(title), 80),
        -duration_sec,
    )

def build_continuous_timeline(cid: str, items: list[tuple[int, int, str, ET.Element]]) -> list[ET.Element]:
    ranked = sorted(
        items,
        key=lambda x: quality_score(x[3], cid, max(0, x[1] - x[0])),
        reverse=True,
    )
    chosen: list[list] = []
    for start_ts, stop_ts, tz_str, prog in ranked:
        dur = stop_ts - start_ts
        if dur <= 0:
            continue
        if is_channel_placeholder(cid, (prog.findtext("title") or "").strip(), dur):
            continue

        overlap_total = 0
        for a_start, a_stop, _, _ in chosen:
            ov = min(stop_ts, a_stop) - max(start_ts, a_start)
            if ov > 0:
                overlap_total += ov

        if overlap_total > dur * 0.5:
            continue
        chosen.append([start_ts, stop_ts, tz_str, prog])

    chosen.sort(key=lambda x: x[0])

    for i in range(1, len(chosen)):
        prev = chosen[i - 1]
        curr = chosen[i]
        diff = curr[0] - prev[1]
        if diff < 0 or (0 < diff <= 900):
            curr[0] = prev[1]

    result: list[ET.Element] = []
    for start_ts, stop_ts, tz_str, prog in chosen:
        if stop_ts <= start_ts:
            continue
        prog.set("start", format_xmltv_ts(start_ts, tz_str))
        prog.set("stop", format_xmltv_ts(stop_ts, tz_str))
        result.append(prog)
    return result

def main() -> None:
    valid_urls = [u for u in EPG_URLS if not SELF_OUTPUT_RE.search(u.split("?")[0])]
    if not valid_urls:
        raise RuntimeError(
            "EPG_URLS solo apunta a tus archivos de salida (epg.xml / miEPG.xml / miEPG.xml.gz). "
            "Pon en EPG_URLS las URLs XMLTV de origen."
        )

    allowed_channels = load_allowed_channels(CHANNELS_FILE)
    merged = ET.Element("tv")
    seen_channels = set()
    by_channel: dict[str, list[tuple[int, int, str, ET.Element]]] = {}

    for url in valid_urls:
        root = ET.fromstring(download_xml(url))
        for ch in root.findall("channel"):
            cid = (ch.attrib.get("id") or "").strip()
            if not cid or cid in seen_channels:
                continue
            if allowed_channels and cid.lower() not in allowed_channels:
                continue
            seen_channels.add(cid)
            ch.set("id", cid)
            if allowed_channels:
                dn = ch.find("display-name")
                if dn is None:
                    dn = ET.SubElement(ch, "display-name")
                dn.text = allowed_channels[cid.lower()]
            merged.append(ch)

        for prog in root.findall("programme"):
            cid = (prog.attrib.get("channel") or "").strip()
            if not cid:
                continue
            if allowed_channels and cid.lower() not in allowed_channels:
                continue
            start = (prog.attrib.get("start") or "").strip()
            stop = (prog.attrib.get("stop") or "").strip()
            if not start or not stop:
                continue
            start_ts = parse_xmltv_ts(start)
            stop_ts = parse_xmltv_ts(stop)
            if not start_ts or stop_ts <= start_ts:
                continue
            tz_str = extract_tz(start)
            prog.set("channel", cid)
            normalize_programme(prog)
            by_channel.setdefault(cid, []).append((start_ts, stop_ts, tz_str, prog))

    for cid, items in by_channel.items():
        for prog in build_continuous_timeline(cid, items):
            merged.append(prog)

    tree = ET.ElementTree(merged)
    ET.indent(tree, space="  ")
    tree.write("epg.xml", encoding="utf-8", xml_declaration=True)
    tree.write("miEPG.xml", encoding="utf-8", xml_declaration=True)
    with gzip.open("miEPG.xml.gz", "wb") as gz:
        tree.write(gz, encoding="utf-8", xml_declaration=True)

if __name__ == "__main__":
    main()
