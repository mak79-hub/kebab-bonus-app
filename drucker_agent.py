"""Lokaler Küchen-Druckagent für Epson-USB- und ESC/POS-Netzwerkdrucker."""
import argparse
import json
import os
import socket
import stat
import sys
import time
import urllib.error
import urllib.request


APP_URL = os.environ.get("KEBAB_APP_URL", "").rstrip("/")
TOKEN = os.environ.get("PRINT_AGENT_TOKEN", "")
PRINT_MODE = os.environ.get("PRINT_MODE", "disabled").lower()
PRINTER_HOST = os.environ.get("PRINTER_HOST", "")
PRINTER_NAME = os.environ.get("PRINTER_NAME", "")
PRINTER_DEVICE = os.environ.get("PRINTER_DEVICE", "/dev/usb/lp0")
PRINTER_PORT = int(os.environ.get("PRINTER_PORT", "9100"))


def api(path, method="GET", data=None):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    request = urllib.request.Request(
        APP_URL + path,
        data=body,
        method=method,
        headers={"X-Print-Agent-Token": TOKEN, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def namen(liste):
    return ", ".join(str(x.get("name") if isinstance(x, dict) else x) for x in (liste or []))


def beleg(payload):
    def sauber(value):
        if isinstance(value, str):
            return "".join(c if ord(c) >= 32 and ord(c) != 127 else " " for c in value)
        if isinstance(value, dict):
            return {k: sauber(v) for k, v in value.items()}
        if isinstance(value, list):
            return [sauber(v) for v in value]
        return value
    payload = sauber(payload)
    kunde = payload.get("kunde") or {}
    lines = [
        payload.get("shop_name") or "KEBAP HOEHLE XXL",
        "BESTELLUNG #" + str(payload.get("bestellnummer", "")),
        f"{payload.get('bestellart', '')} | {payload.get('quelle', '')}",
        "=" * 42,
    ]
    if payload.get("tisch"):
        lines.insert(2, "TISCH / GAST: " + str(payload["tisch"]))
    for item in payload.get("positionen") or []:
        lines.append(f"{item.get('menge', 1)}x {item.get('produkt', '')} {item.get('variante', '')}".strip())
        if item.get("menue"):
            menu = item["menue"]
            lines.append("  MENUE: " + str(menu.get("name") if isinstance(menu, dict) else menu))
        if item.get("beilage"):
            lines.append("  BEILAGE: " + str(item["beilage"]))
        if item.get("saucen"):
            lines.append("  SOSSEN: " + namen(item["saucen"]))
        if item.get("ohne"):
            lines.append("  OHNE: " + namen(item["ohne"]))
        if item.get("extras"):
            lines.append("  EXTRAS: " + namen(item["extras"]))
        if item.get("hinweis"):
            lines.append("  HINWEIS: " + str(item["hinweis"]))
        lines.append("-" * 42)
    if kunde.get("name"):
        lines.append("KUNDE: " + kunde["name"])
    if kunde.get("telefon"):
        lines.append("TEL: " + kunde["telefon"])
    if kunde.get("adresse"):
        lines.append("ADRESSE: " + kunde["adresse"])
    if kunde.get("zeit"):
        lines.append("ZEIT: " + kunde["zeit"])
    if kunde.get("hinweis"):
        lines.append("HINWEIS: " + kunde["hinweis"])
    lines.extend(["", "", ""])
    return "\n".join(lines)


def windows_usb(daten):
    try:
        import win32print
    except ImportError as error:
        raise RuntimeError("Für USB unter Windows bitte pywin32 installieren.") from error
    if not PRINTER_NAME:
        raise RuntimeError("PRINTER_NAME muss den installierten Epson-Drucker angeben.")
    handle = win32print.OpenPrinter(PRINTER_NAME)
    try:
        win32print.StartDocPrinter(handle, 1, ("Küchenbon", None, "RAW"))
        try:
            win32print.StartPagePrinter(handle)
            if win32print.WritePrinter(handle, daten) != len(daten):
                raise OSError("Unvollständige Übergabe an die Windows-Druckwarteschlange.")
            win32print.EndPagePrinter(handle)
            win32print.EndDocPrinter(handle)
        except Exception:
            win32print.AbortPrinter(handle)
            raise
    finally:
        win32print.ClosePrinter(handle)


def drucken(text):
    # Epson PC858: westeuropäische Umlaute und Eurozeichen.
    daten = b"\x1b@\x1bt\x13" + text.encode("cp858", errors="replace") + b"\n\n\x1dV\x00"
    if PRINT_MODE == "escpos_usb":
        if sys.platform == "win32":
            windows_usb(daten)
        elif sys.platform.startswith("linux"):
            fd = os.open(PRINTER_DEVICE, os.O_WRONLY)
            try:
                if not stat.S_ISCHR(os.fstat(fd).st_mode):
                    raise OSError("PRINTER_DEVICE muss auf das USB-Druckgerät zeigen.")
                rest = memoryview(daten)
                while rest:
                    anzahl = os.write(fd, rest)
                    if not anzahl:
                        raise OSError("Unvollständige Übergabe an den USB-Drucker.")
                    rest = rest[anzahl:]
            finally:
                os.close(fd)
        else:
            raise RuntimeError("USB-Druck wird unter Windows und Linux unterstützt.")
    elif PRINT_MODE == "escpos_tcp":
        if not PRINTER_HOST:
            raise RuntimeError("PRINTER_HOST fehlt.")
        with socket.create_connection((PRINTER_HOST, PRINTER_PORT), timeout=10) as verbindung:
            verbindung.sendall(daten)
    else:
        raise RuntimeError("PRINT_MODE auf escpos_usb oder escpos_tcp setzen.")


def bearbeite_auftrag(auftrag):
    meldung = {"schluessel": auftrag["schluessel"], "status": "GEDRUCKT"}
    try:
        drucken(beleg(auftrag["payload"]))
    except Exception as error:
        meldung.update(status="FEHLER", fehler=str(error))
    # Bei verlorenem ACK nur die Rückmeldung wiederholen. Nie den Bon neu ausgeben.
    while True:
        try:
            api(f"/api/druckauftraege/{auftrag['id']}/status", "POST", meldung)
            return
        except urllib.error.HTTPError as error:
            if error.code in (404, 409):
                print("Übernahme nicht mehr gültig. Bon an der Theke prüfen.", flush=True)
                return
            print("Druckstatus nicht bestätigt:", error, flush=True)
        except (OSError, ValueError) as error:
            print("Druckstatus nicht bestätigt:", error, flush=True)
        time.sleep(2)


def run():
    if PRINT_MODE not in ("escpos_usb", "escpos_tcp"):
        raise SystemExit("Druckdienst deaktiviert. PRINT_MODE auf escpos_usb oder escpos_tcp setzen.")
    if not APP_URL or not TOKEN:
        raise SystemExit("KEBAB_APP_URL und PRINT_AGENT_TOKEN müssen gesetzt sein.")
    while True:
        try:
            auftrag = api("/api/druckauftraege/uebernehmen", "POST", {}).get("auftrag")
            if auftrag:
                bearbeite_auftrag(auftrag)
                continue
        except (OSError, ValueError) as error:
            print("Druckdienst nicht erreichbar:", error, flush=True)
        time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="Nur einen lokalen Testbon drucken.")
    if parser.parse_args().test:
        drucken("USB / ESC-POS TEST\nKüche · Döner · 12,50 €\nENDE TESTBON")
    else:
        run()
