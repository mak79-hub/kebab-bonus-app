# kebab-bonus-app

## Neue Bestellbereiche

- `/bestellen` – Kunden-App mit Abholung und Lieferung
- `/mitarbeiter-bestellung` – Bestellaufnahme für Telefon und Theke
- `/bestellterminal/1` – Kundenmonitor 1
- `/bestellterminal/2` – Kundenmonitor 2
- `/theke` – kompakte Bestellübersicht und Direktzahlung

Jede Bestellung erzeugt sofort einen Küchenbon. Bis ein Druckagent ihn übernimmt,
bleibt der Bon mit dem Status `BEREIT` in der Warteschlange.

## Epson TM-T88V über USB

Der Drucker wird per USB an einen eingeschalteten Rechner im Laden angeschlossen.
Auf diesem Rechner läuft `drucker_agent.py` mit Python 3.

**Windows (PowerShell)**

Den Epson als USB-Drucker installieren und den genauen Namen unter
„Drucker & Scanner“ ablesen. In PowerShell im Ordner des Agenten ausführen:

```powershell
py -m pip install pywin32
$env:PRINT_MODE = "escpos_usb"
$env:PRINTER_NAME = "Hier den installierten Epson-Druckernamen einsetzen"
py drucker_agent.py --test
```

**Linux**

Den USB-Gerätepfad und die Schreibberechtigung des Kontos prüfen, unter dem der
Agent läuft. Den Pfad gegebenenfalls anpassen.

```sh
export PRINT_MODE=escpos_usb
export PRINTER_DEVICE=/dev/usb/lp0
python3 drucker_agent.py --test
```

Der lokale Testbon enthält Umlaute und ein Eurozeichen und löst den Schnitt aus.
Für den Bestellbetrieb zusätzlich die Umgebungsvariablen `KEBAB_APP_URL`
(`https://kebab-bonus-app.onrender.com`) und `PRINT_AGENT_TOKEN` setzen.
Das geheime Token muss mit der Einstellung des Servers übereinstimmen.
Danach den Agenten im selben Fenster ohne `--test` starten. Ein laufender Agent
verarbeitet auch ältere bereitstehende Bons. Vor der ersten Inbetriebnahme an
der Theke prüfen, welche Bestellungen noch gedruckt werden sollen.

Beim Umstieg zuerst den alten Agenten stoppen und laufende Ausgaben prüfen.
Nach dem Serverupdate die neue Agentenversion starten. Für Netzwerkdrucker
funktionieren weiterhin `PRINT_MODE=escpos_tcp`, `PRINTER_HOST` und
`PRINTER_PORT` (Standard 9100).

Ein Bon wird jeweils einem Agenten zugeteilt. Geht dessen Rückmeldung verloren,
sendet er das Ergebnis erneut. Die Theke bietet bei gemeldetem Fehler oder nach
fünf Minuten ohne Bestätigung „Bon prüfen und erneut drucken“ an. Vor der
Wiederholung Papierbon und lokale Warteschlange prüfen. Unter Windows bestätigt
der Agent die Übergabe an die Windows-Druckwarteschlange.

## SumUp je Station

```text
SUMUP_READER_ID=<Theke>
SUMUP_READER_TERMINAL_1=<Bestellmonitor-1>
SUMUP_READER_TERMINAL_2=<Bestellmonitor-2>
```

Die Kopplung erfolgt als Chef über:

- `/sumup-einrichten?station=THEKE`
- `/sumup-einrichten?station=TERMINAL_1`
- `/sumup-einrichten?station=TERMINAL_2`

# Aktueller Stand

Die maßgebliche Einrichtungs-, Sicherheits- und Abnahmebeschreibung steht in
[STARTBEREIT.md](STARTBEREIT.md). Die folgenden älteren Projektnotizen bleiben
zur Nachvollziehbarkeit erhalten.

