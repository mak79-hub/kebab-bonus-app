"""Tischbesuche, Teilrechnungen und geräteunabhängiges Kassieren."""

import secrets

from flask import (
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from itsdangerous import BadData, URLSafeSerializer

from shop import transaction


class TischFehler(Exception):
    def __init__(self, text, status=409):
        super().__init__(text)
        self.status = status


def schema(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tisch_config (
            id boolean PRIMARY KEY DEFAULT true CHECK (id),
            anzahl integer NOT NULL DEFAULT 0, bar boolean NOT NULL DEFAULT true,
            karte boolean NOT NULL DEFAULT true, geraet text NOT NULL DEFAULT 'Kartengerät');
        INSERT INTO tisch_config(id) VALUES (true) ON CONFLICT DO NOTHING;
        CREATE TABLE IF NOT EXISTS restaurant_tische (
            nr integer PRIMARY KEY, besuch integer NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS tisch_zahlungen (
            id text PRIMARY KEY, tisch integer NOT NULL REFERENCES restaurant_tische(nr),
            besuch integer NOT NULL, betrag numeric(12,2) NOT NULL, art text NOT NULL,
            bezeichnung text NOT NULL, status text NOT NULL DEFAULT 'OFFEN',
            erstellt_am timestamptz NOT NULL DEFAULT now(), beendet_am timestamptz);
        CREATE TABLE IF NOT EXISTS tisch_gaeste (
            id bigserial PRIMARY KEY, tisch integer NOT NULL REFERENCES restaurant_tische(nr),
            besuch integer NOT NULL, platz integer NOT NULL, eigentuemer text NOT NULL,
            zugang text NOT NULL UNIQUE, zahlung text REFERENCES tisch_zahlungen(id),
            UNIQUE(tisch, besuch, platz), UNIQUE(tisch, besuch, eigentuemer));
        ALTER TABLE bestellungen ADD COLUMN IF NOT EXISTS tisch_gast_id bigint REFERENCES tisch_gaeste(id);
        -- Before the tablet was installed there was no kitchen acknowledgement.
        -- Do not replay old tickets on installation. New inserts start unprepared.
        ALTER TABLE bestellungen ADD COLUMN IF NOT EXISTS kueche_erledigt boolean NOT NULL DEFAULT true;
        ALTER TABLE bestellungen ALTER COLUMN kueche_erledigt SET DEFAULT false;
        CREATE INDEX IF NOT EXISTS idx_bestellung_tischgast ON bestellungen(tisch_gast_id);
    """)


def konfiguration(cur, lock=False):
    cur.execute(
        "SELECT anzahl,bar,karte,geraet FROM tisch_config WHERE id"
        + (" FOR SHARE" if lock else "")
    )
    anzahl, bar, karte, geraet = cur.fetchone()
    return dict(anzahl=anzahl, bar=bar, karte=karte, geraet=geraet)


def besuch(cur, nr, lock=False):
    if not 1 <= nr <= konfiguration(cur, lock)["anzahl"]:
        raise TischFehler("Dieser Tisch ist nicht für Bestellungen freigegeben.", 404)
    cur.execute(
        "SELECT besuch FROM restaurant_tische WHERE nr=%s"
        + (" FOR UPDATE" if lock else ""),
        (nr,),
    )
    return cur.fetchone()[0]


def signierer():
    return URLSafeSerializer(current_app.secret_key, salt="tisch-bestellung-v1")


def gast_fuer_bestellung(cur, daten, personal):
    ticket = daten.get("tisch_ticket")
    if not isinstance(ticket, str) or len(ticket) > 4096:
        raise TischFehler("Bitte den Tisch-QR-Code erneut öffnen.", 403)
    try:
        auftrag = signierer().loads(ticket)
    except (BadData, TypeError):
        raise TischFehler("Bitte den Tisch-QR-Code erneut öffnen.", 403)
    if auftrag["browser"] != session.get("_order_owner") or (
        auftrag["kellner"] and not personal
    ):
        raise TischFehler("Bitte die Speisekarte auf diesem Gerät neu öffnen.", 403)
    nr = auftrag["nr"]
    runde = besuch(cur, nr, lock=True)
    if runde != auftrag["besuch"]:
        raise TischFehler(
            "Dieser Tischbesuch ist abgeschlossen. Bitte den Tischcode neu scannen."
        )
    cur.execute(
        """SELECT id,platz,zahlung FROM tisch_gaeste
                   WHERE tisch=%s AND besuch=%s AND eigentuemer=%s""",
        (nr, runde, auftrag["konto"]),
    )
    row = cur.fetchone()
    if row:
        if row[2]:
            raise TischFehler(
                "Diese Rechnung wird gerade kassiert oder ist bereits bezahlt."
            )
        return row[0], f"{nr}.{row[1]}"
    cur.execute(
        """INSERT INTO tisch_gaeste(tisch,besuch,platz,eigentuemer,zugang)
                   SELECT %s,%s,COALESCE(MAX(platz),0)+1,%s,%s FROM tisch_gaeste WHERE tisch=%s AND besuch=%s
                   RETURNING id,platz""",
        (nr, runde, auftrag["konto"], secrets.token_urlsafe(24), nr, runde),
    )
    gast_id, platz = cur.fetchone()
    return gast_id, f"{nr}.{platz}"


def offene_rechnungen(cur, nr, runde):
    cur.execute(
        """
        SELECT g.id,g.platz,g.zahlung,b.id,b.tagesnummer,b.gesamtbetrag
        FROM tisch_gaeste g JOIN bestellungen b ON b.tisch_gast_id=g.id
        WHERE g.tisch=%s AND g.besuch=%s AND b.status='WARTET_AUF_ZAHLUNG'
        ORDER BY g.platz,b.id
    """,
        (nr, runde),
    )
    gaeste = {}
    tickets = {}
    for gast, platz, zahlung, bid, nummer, betrag in cur.fetchall():
        rechnung = gaeste.setdefault(
            gast,
            dict(id=gast, platz=platz, zahlung=zahlung, cent=0, version=bid, posten=[]),
        )
        rechnung["cent"] += int(betrag * 100)
        rechnung["version"] = bid
        tickets[bid] = rechnung
    if tickets:
        cur.execute(
            """SELECT bestellung_id,menge,produkt_name,variante,gesamtpreis FROM bestellpositionen
                       WHERE bestellung_id=ANY(%s) ORDER BY bestellung_id,id""",
            (list(tickets),),
        )
        for bid, menge, name, variante, preis in cur.fetchall():
            tickets[bid]["posten"].append(
                dict(menge=menge, name=name, variante=variante, cent=int(preis * 100))
            )
    return list(gaeste.values())


def install(app, legacy, access, connect):
    @app.errorhandler(TischFehler)
    def tisch_fehler(error):
        if request.is_json:
            return jsonify(ok=False, fehler=str(error)), error.status
        return render_template(
            "tischservice.html", seite="fehler", meldung=str(error)
        ), error.status

    @app.template_filter("eurocent")
    def eurocent(value):
        return f"{value // 100},{value % 100:02d} €"

    @app.route("/chef-tische", methods=["GET", "POST"])
    def chef_tische():
        with transaction(connect) as cur:
            if request.method == "POST":
                nr = request.form.get("anzahl", type=int)
                bar = "bar" in request.form
                karte = "karte" in request.form
                geraet = request.form.get("geraet", "").strip() or "Kartengerät"
                if (
                    nr is None
                    or not 0 <= nr <= 200
                    or len(geraet) > 50
                    or (nr and not (bar or karte))
                ):
                    raise TischFehler(
                        "Bitte 0 bis 200 Tische, einen kurzen Gerätenamen und mindestens eine Zahlungsart wählen.",
                        400,
                    )
                cur.execute("SELECT id FROM tisch_config WHERE id FOR UPDATE")
                cur.execute(
                    """SELECT 1 FROM tisch_gaeste g JOIN bestellungen b ON b.tisch_gast_id=g.id
                               WHERE g.tisch>%s AND b.status='WARTET_AUF_ZAHLUNG' LIMIT 1""",
                    (nr,),
                )
                if cur.fetchone():
                    raise TischFehler(
                        "An einem zu entfernenden Tisch sind noch Rechnungen offen."
                    )
                cur.execute(
                    "INSERT INTO restaurant_tische(nr) SELECT generate_series(1,%s) ON CONFLICT DO NOTHING",
                    (nr,),
                )
                cur.execute(
                    "UPDATE tisch_config SET anzahl=%s,bar=%s,karte=%s,geraet=%s WHERE id",
                    (nr, bar, karte, geraet),
                )
                access.audit(cur, "TABLE_CONFIG_CHANGED")
                return redirect(url_for("chef_tische", gespeichert=1))
            config = konfiguration(cur)
        return render_template("tischservice.html", seite="chef", config=config)

    @app.route("/chef-tische/druck")
    def chef_tische_druck():
        with transaction(connect) as cur:
            anzahl = konfiguration(cur)["anzahl"]
        nummern = range(1, anzahl + 1) if request.args.get("art") == "einzeln" else [0]
        if not anzahl:
            raise TischFehler("Bitte zuerst Tische einrichten.")
        return render_template("tischservice.html", seite="druck", nummern=nummern)

    @app.route("/chef-tische/qr/<int:nr>.png")
    def chef_tische_qr(nr):
        import io
        import qrcode
        from flask import send_file

        with transaction(connect) as cur:
            if nr and nr > konfiguration(cur)["anzahl"]:
                abort(404)
        ziel = (
            url_for("tisch_karte", nr=nr, _external=True)
            if nr
            else url_for("tisch_wahl", _external=True)
        )
        bild = io.BytesIO()
        qrcode.make(ziel).save(bild, format="PNG")
        bild.seek(0)
        return send_file(bild, mimetype="image/png")

    def tischauswahl(kellner):
        with transaction(connect) as cur:
            config = konfiguration(cur)
            if not config["anzahl"]:
                raise TischFehler(
                    "Der Tischservice ist noch nicht freigeschaltet.", 404
                )
            if "nr" in request.args:
                nr = request.args.get("nr", type=int) or 0
                besuch(cur, nr)
                return redirect(
                    url_for("kellner_tisch" if kellner else "tisch_karte", nr=nr)
                )
            summen = {}
            if kellner:
                cur.execute("""SELECT g.tisch,SUM(b.gesamtbetrag) FROM tisch_gaeste g JOIN bestellungen b
                               ON b.tisch_gast_id=g.id WHERE b.status='WARTET_AUF_ZAHLUNG' GROUP BY g.tisch""")
                summen = {nr: int(summe * 100) for nr, summe in cur.fetchall()}
        return render_template(
            "tischservice.html",
            seite="wahl",
            kellner=kellner,
            config=config,
            summen=summen,
        )

    @app.route("/tisch")
    def tisch_wahl():
        return tischauswahl(bool(access.staff()))

    @app.route("/kellner")
    def kellner_start():
        return tischauswahl(True)

    @app.route("/tisch/teilen/<zugang>", methods=["GET", "POST"])
    def tisch_beitritt(zugang):
        with transaction(connect) as cur:
            cur.execute(
                """SELECT g.tisch,g.besuch,g.eigentuemer,g.platz FROM tisch_gaeste g JOIN restaurant_tische t
                           ON t.nr=g.tisch AND t.besuch=g.besuch WHERE g.zugang=%s AND g.zahlung IS NULL""",
                (zugang,),
            )
            row = cur.fetchone()
            if not row:
                raise TischFehler(
                    "Diese gemeinsame Rechnung ist geschlossen oder wird gerade kassiert."
                )
        if request.method == "GET":
            return render_template(
                "tischservice.html", seite="einladung", nr=row[0], platz=row[3]
            )
        session["tisch_einladung"] = list(row[:3])
        return redirect(url_for("tisch_karte", nr=row[0]))

    @app.post("/tisch/<int:nr>/einzeln")
    def tisch_einzeln(nr):
        einladung = session.get("tisch_einladung", [])
        if einladung and einladung[0] == nr:
            session.pop("tisch_einladung")
        return redirect(url_for("tisch_karte", nr=nr), 303)

    def speisekarte(nr, kellner):
        with transaction(connect) as cur:
            runde = besuch(cur, nr)
            konto = session["_order_owner"]
            gemeinsam = False
            if kellner:
                gast = request.args.get("gast", type=int)
                if gast:
                    cur.execute(
                        "SELECT eigentuemer FROM tisch_gaeste WHERE id=%s AND tisch=%s AND besuch=%s",
                        (gast, nr, runde),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise TischFehler(
                            "Dieser Gast gehört nicht zu diesem Tischbesuch."
                        )
                    konto = row[0]
                else:
                    konto = secrets.token_urlsafe(24)
            else:
                einladung = session.get("tisch_einladung", [])
                if einladung[:2] == [nr, runde]:
                    konto = einladung[2]
                    gemeinsam = True
            cur.execute(
                """SELECT g.platz,g.zugang,g.zahlung,
                           (SELECT SUM(b.gesamtbetrag) FROM bestellungen b WHERE b.tisch_gast_id=g.id AND b.status<>'STORNIERT')
                           FROM tisch_gaeste g WHERE g.tisch=%s AND g.besuch=%s AND g.eigentuemer=%s""",
                (nr, runde, konto),
            )
            row = cur.fetchone()
            if row and row[2]:
                raise TischFehler(
                    "Diese Teilrechnung wird kassiert oder ist bereits bezahlt."
                )
        ticket = signierer().dumps(
            dict(
                nr=nr,
                besuch=runde,
                konto=konto,
                browser=session["_order_owner"],
                kellner=kellner,
            )
        )
        teilen = (
            url_for("tisch_beitritt", zugang=row[1], _external=True)
            if row and not kellner
            else None
        )
        return render_template(
            "bestellen.html",
            app_mode="tisch",
            station="",
            bestellquelle="TISCH",
            tisch_nr=nr,
            platz=row[0] if row else None,
            offen_cent=int(row[3] * 100) if row and row[3] else 0,
            teilen=teilen,
            tisch_ticket=ticket,
            kellner=kellner,
            gemeinsam=gemeinsam,
        )

    @app.route("/tisch/<int:nr>")
    def tisch_karte(nr):
        if access.staff():
            return redirect(url_for("kellner_tisch", nr=nr))
        return speisekarte(nr, False)

    @app.route("/kellner/<int:nr>/gast/<int:gast>/qr")
    def kellner_gastcode(nr, gast):
        with transaction(connect) as cur:
            runde = besuch(cur, nr)
            cur.execute(
                "SELECT platz,zugang FROM tisch_gaeste WHERE id=%s AND tisch=%s AND besuch=%s AND zahlung IS NULL",
                (gast, nr, runde),
            )
            row = cur.fetchone()
            if not row:
                raise TischFehler("Diese Teilrechnung ist nicht offen.")
        qr = legacy["make_qr_code"](
            url_for("tisch_beitritt", zugang=row[1], _external=True)
        )
        return render_template(
            "tischservice.html", seite="gastcode", nr=nr, platz=row[0], qr=qr
        )

    @app.route("/kellner/<int:nr>/bestellen")
    def kellner_bestellen(nr):
        return speisekarte(nr, True)

    @app.route("/kellner/<int:nr>")
    def kellner_tisch(nr):
        with transaction(connect) as cur:
            runde = besuch(cur, nr)
            gaeste = offene_rechnungen(cur, nr, runde)
            config = konfiguration(cur)
        return render_template(
            "tischservice.html", seite="tisch", nr=nr, config=config, gaeste=gaeste
        )

    @app.post("/kellner/<int:nr>/kassieren")
    def kellner_kassieren(nr):
        with transaction(connect) as cur:
            runde = besuch(cur, nr, lock=True)
            gaeste = offene_rechnungen(cur, nr, runde)
            auswahl = set(request.form.getlist("gast"))
            posten = [
                g
                for g in gaeste
                if not g["zahlung"] and f"{g['id']}.{g['version']}" in auswahl
            ]
            if not auswahl or len(posten) != len(auswahl):
                raise TischFehler(
                    "Die Auswahl hat sich geändert. Bitte den Tisch neu öffnen und die Beträge prüfen."
                )
            config = konfiguration(cur)
            art = request.form.get("art")
            if art not in ("bar", "karte") or not config[art]:
                raise TischFehler("Diese Zahlungsart ist nicht freigeschaltet.", 400)
            betrag = sum(g["cent"] for g in posten)
            key = secrets.token_urlsafe(24)
            name = "Bar" if art == "bar" else config["geraet"]
            cur.execute(
                """INSERT INTO tisch_zahlungen(id,tisch,besuch,betrag,art,bezeichnung)
                           VALUES (%s,%s,%s,%s::numeric/100,%s,%s)""",
                (key, nr, runde, betrag, art, name),
            )
            cur.execute(
                "UPDATE tisch_gaeste SET zahlung=%s WHERE id=ANY(%s)",
                (key, [g["id"] for g in posten]),
            )
            access.audit(cur, "TABLE_PAYMENT_RESERVED", key)
        return redirect(url_for("kellner_zahlung", key=key), 303)

    @app.route("/kellner/zahlung/<key>", methods=["GET", "POST"])
    def kellner_zahlung(key):
        with transaction(connect) as cur:
            cur.execute("SELECT tisch FROM tisch_zahlungen WHERE id=%s", (key,))
            row = cur.fetchone()
            if not row:
                abort(404)
            nr = row[0]
            cur.execute(
                "SELECT besuch FROM restaurant_tische WHERE nr=%s FOR UPDATE", (nr,)
            )
            aktueller_besuch = cur.fetchone()[0]
            cur.execute(
                "SELECT besuch,art,bezeichnung,betrag,status FROM tisch_zahlungen WHERE id=%s FOR UPDATE",
                (key,),
            )
            runde, art, name, betrag, status = cur.fetchone()
            cur.execute(
                "SELECT id,platz FROM tisch_gaeste WHERE zahlung=%s ORDER BY platz",
                (key,),
            )
            gaeste = cur.fetchall()
            if request.method == "POST":
                aktion = request.form.get("aktion")
                if aktion not in ("bestaetigen", "freigeben"):
                    raise TischFehler("Unbekannte Zahlungsaktion.", 400)
                ziel = "BEZAHLT" if aktion == "bestaetigen" else "FREIGEGEBEN"
                if status == ziel:
                    return redirect(request.path, 303)
                if status != "OFFEN" or runde != aktueller_besuch:
                    raise TischFehler(
                        "Dieser Kassiervorgang ist bereits abgeschlossen."
                    )
                if ziel == "FREIGEGEBEN":
                    cur.execute(
                        "UPDATE tisch_gaeste SET zahlung=NULL WHERE zahlung=%s", (key,)
                    )
                else:
                    cur.execute(
                        """SELECT id,kunde_id,gesamtbetrag,punkte_gutgeschrieben FROM bestellungen
                                   WHERE tisch_gast_id=ANY(%s) AND status='WARTET_AUF_ZAHLUNG' ORDER BY id FOR UPDATE""",
                        ([g[0] for g in gaeste],),
                    )
                    bestellungen = cur.fetchall()
                    if sum(b[2] for b in bestellungen) != betrag:
                        raise TischFehler(
                            "Der Rechnungsbetrag hat sich geändert. Bitte die Auswahl erneut prüfen."
                        )
                    for bid, kunde, summe, gutgeschrieben in bestellungen:
                        punkte = (
                            legacy["purchase_points"](cur, summe)
                            if kunde and not gutgeschrieben
                            else 0
                        )
                        if punkte:
                            cur.execute(
                                "INSERT INTO punkte_bewegungen(kunde_id,typ,punkte) VALUES (%s,'GUTSCHRIFT',%s)",
                                (kunde, punkte),
                            )
                        cur.execute(
                            """UPDATE bestellungen SET status='BEZAHLT',bezahlt_am=now(),zahlungsart=%s,
                                       punkte_gutgeschrieben=true,vergebene_punkte=%s WHERE id=%s""",
                            ("BAR" if art == "bar" else "KARTE_EXTERN", punkte, bid),
                        )
                    cur.execute(
                        """SELECT 1 FROM tisch_gaeste g JOIN bestellungen b ON b.tisch_gast_id=g.id
                                   WHERE g.tisch=%s AND g.besuch=%s AND b.status='WARTET_AUF_ZAHLUNG' LIMIT 1""",
                        (nr, runde),
                    )
                    if not cur.fetchone():
                        cur.execute(
                            "UPDATE restaurant_tische SET besuch=besuch+1 WHERE nr=%s",
                            (nr,),
                        )
                cur.execute(
                    "UPDATE tisch_zahlungen SET status=%s,beendet_am=now() WHERE id=%s",
                    (ziel, key),
                )
                access.audit(cur, "TABLE_PAYMENT_" + ziel, key)
                return redirect(request.path, 303)
        return render_template(
            "tischservice.html",
            seite="zahlung",
            nr=nr,
            art=art,
            name=name,
            cent=int(betrag * 100),
            status=status,
            gaeste=gaeste,
        )

    @app.route("/kueche")
    def kueche_tablet():
        with transaction(connect) as cur:
            cur.execute("""SELECT b.id,d.payload FROM druckauftraege d JOIN bestellungen b ON d.bestellung_id=b.id
                           WHERE d.typ='KUECHE' AND NOT b.kueche_erledigt AND b.status<>'STORNIERT'

                           ORDER BY d.erstellt_am,d.id LIMIT 150""")
            bons = cur.fetchall()
        return render_template("tischservice.html", seite="kueche", bons=bons)

    @app.post("/kueche/<int:bid>/fertig")
    def kueche_fertig(bid):
        with transaction(connect) as cur:
            cur.execute(
                "UPDATE bestellungen SET kueche_erledigt=true WHERE id=%s", (bid,)
            )
        return redirect(url_for("kueche_tablet"), 303)
