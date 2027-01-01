import gzip
import os
import re
import urllib.request
import xml.etree.ElementTree as ET

EPG_URLS = [u.strip() for u in os.environ["EPG_URLS"].split(",") if u.strip()]
TARGET_CHANNELS = {
    c.strip().lower()
    for c in os.environ.get("TARGET_CHANNELS", "").split(",")
    if c.strip()
}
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

def download_xml(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    if url.lower().endswith(".gz") or data[:2] == b"\x1f\x8b":
        return gzip.decompress(data)
    return data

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

    for extra in titles[1:]:
        prog.remove(extra)

def main() -> None:
    merged = ET.Element("tv")
    seen_channels = set()
    seen_programmes = set()

    for url in EPG_URLS:
        root = ET.fromstring(download_xml(url))
        for ch in root.findall("channel"):
            cid = (ch.attrib.get("id") or "").strip()
            if not cid or cid in seen_channels:
                continue
            seen_channels.add(cid)
            ch.set("id", cid)
            merged.append(ch)

        for prog in root.findall("programme"):
            cid = (prog.attrib.get("channel") or "").strip()
            start = (prog.attrib.get("start") or "").strip()
            stop = (prog.attrib.get("stop") or "").strip()
            if not cid or not start:
                continue
            key = (cid, start, stop)
            if key in seen_programmes:
                continue
            seen_programmes.add(key)
            prog.set("channel", cid)

            if not TARGET_CHANNELS or cid.lower() in TARGET_CHANNELS:
                normalize_programme(prog)

            merged.append(prog)

    declared = {ch.attrib.get("id", "") for ch in merged.findall("channel")}
    print(
        "Canales declarados con squirrel:",
        [c for c in sorted(declared) if "squirrel" in c.lower()],
    )

    for prog in merged.findall("programme"):
        cid = prog.attrib.get("channel", "")
        start = prog.attrib.get("start", "")
        if "squirrel" in cid.lower() and start.startswith("202701011"):
            print(
                cid,
                "|",
                start,
                "->",
                prog.attrib.get("stop", ""),
                "|",
                repr(prog.findtext("title")),
            )

    tree = ET.ElementTree(merged)
    ET.indent(tree, space="  ")
    tree.write("epg.xml", encoding="utf-8", xml_declaration=True)

if __name__ == "__main__":
    main()
