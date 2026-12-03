import json
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from bs4 import BeautifulSoup

from test_readiness import login, order, post, sql


def einrichten(env, **änderungen):
    chef = env["app"].test_client()
    login(chef, env, "chef")
    form = {"anzahl": "8", "bar": "on", "karte": "on", "geraet": "VR-Terminal"}
    form.update(änderungen)
    assert post(chef, "/chef-tische", data=form).status_code == 302
    return chef


def ticket(client, path):
    page = client.get(path)
    assert page.status_code == 200
    return json.loads(re.search(r"^const TISCH_TICKET = (.+);$", page.text, re.M)[1])


def warenkorb(kennung):
    return order(
        bestellquelle="TISCH",
        bestellart="VOR_ORT",
        zahlungsart="OFFEN",
        tisch_ticket=kennung,
    )


def bestelle(client, kennung):
    r = post(client, "/api/bestellung", json=warenkorb(kennung))
    assert r.status_code == 200, r.json
    return r.json


def rechnungen(client, nr=5):
    page = BeautifulSoup(client.get(f"/kellner/{nr}").text, "html.parser")
    return [feld["value"] for feld in page.select("input[name=gast]:not([disabled])")]


def test_vier_gaeste_nachbestellung_kueche_kasse_und_neuer_besuch(env):
    chef = einrichten(env)
    assert chef.get("/chef-tische/qr/5.png").data.startswith(b"\x89PNG")
    assert chef.get("/chef-tische/qr/0.png").status_code == 200
    assert (
        len(
            BeautifulSoup(
                chef.get("/chef-tische/druck?art=einzeln").text, "html.parser"
            ).select("img.qr")
        )
        == 8
    )
    clients = [env["app"].test_client() for _ in range(4)]
    assert clients[0].get("/tisch?nr=5").location.endswith("/tisch/5")
    tickets = [ticket(c, "/tisch/5") for c in clients]
    assert sql(env, "SELECT count(*) FROM tisch_gaeste", fetch=True) == [(0,)]
    for i, c in enumerate(clients):
        assert bestelle(c, tickets[i])["tisch"] == f"5.{i + 1}"
    assert bestelle(clients[1], ticket(clients[1], "/tisch/5"))["tisch"] == "5.2"
    personal = env["app"].test_client()
    login(personal, env, "staff")
    assert personal.get("/tisch/5").location.endswith("/kellner/5")
    gast2 = rechnungen(personal)[1].split(".")[0]
    assert (
        bestelle(personal, ticket(personal, f"/kellner/5/bestellen?gast={gast2}"))[
            "tisch"
        ]
        == "5.2"
    )
    assert "Tisch 5.2" in personal.get("/kueche").text
    assert sql(
        env, "SELECT payload->>'tisch' FROM druckauftraege ORDER BY id", fetch=True
    ) == [("5.1",), ("5.2",), ("5.3",), ("5.4",), ("5.2",), ("5.2",)]
    from drucker_agent import beleg

    assert "TISCH / GAST: 5.2" in beleg(
        sql(
            env,
            "SELECT payload FROM druckauftraege ORDER BY id DESC LIMIT 1",
            fetch=True,
        )[0][0]
    )
    assert len(personal.get("/api/theke/bestellungen").json["bestellungen"]) == 6
    gaeste = rechnungen(personal)
    r = post(
        personal,
        "/kellner/5/kassieren",
        data={"gast": [gaeste[0], gaeste[2]], "art": "karte"},
    )
    assert r.status_code == 303
    ziel = r.location
    assert (
        "25,00 €" in personal.get(ziel).text
        and "VR-Terminal" in personal.get(ziel).text
    )
    assert (
        post(clients[0], "/api/bestellung", json=warenkorb(tickets[0])).status_code
        == 409
    )
    assert bestelle(clients[3], tickets[3])["tisch"] == "5.4"
    assert post(personal, ziel, data={"aktion": "bestaetigen"}).status_code == 303
    assert post(personal, ziel, data={"aktion": "bestaetigen"}).status_code == 303
    assert sql(
        env,
        "SELECT count(*) FROM bestellungen WHERE zahlungsart='KARTE_EXTERN' AND status='BEZAHLT'",
        fetch=True,
    ) == [(2,)]
    gaeste = rechnungen(personal)
    assert len(gaeste) == 2
    r = post(personal, "/kellner/5/kassieren", data={"gast": gaeste, "art": "bar"})
    assert "62,50 €" in personal.get(r.location).text
    assert post(personal, r.location, data={"aktion": "bestaetigen"}).status_code == 303
    assert (
        post(clients[0], "/api/bestellung", json=warenkorb(tickets[0])).status_code
        == 409
    )
    assert bestelle(clients[0], ticket(clients[0], "/tisch/5"))["tisch"] == "5.1"


def test_gemeinsamer_gastcode_kellner_ausfall_und_doppelklick(env):
    chef = einrichten(env)
    kellner = env["app"].test_client()
    login(kellner, env, "staff")
    neu = ticket(kellner, "/kellner/2/bestellen")
    data = warenkorb(neu)
    r = post(kellner, "/api/bestellung", json=data)
    repeat = post(kellner, "/api/bestellung", json=data)
    assert (
        repeat.json["wiederholt"] and repeat.json["tisch"] == r.json["tisch"] == "2.1"
    )
    id_, share = sql(env, "SELECT id,zugang FROM tisch_gaeste", fetch=True)[0]
    assert "data:image/png;base64," in kellner.get(f"/kellner/2/gast/{id_}/qr").text
    invited = env["app"].test_client()
    assert "Gemeinsam auf 2.1 bestellen?" in invited.get("/tisch/teilen/" + share).text
    assert post(invited, "/tisch/teilen/" + share).location.endswith("/tisch/2")
    assert bestelle(invited, ticket(invited, "/tisch/2"))["tisch"] == "2.1"
    alt = rechnungen(kellner, 2)
    assert bestelle(invited, ticket(invited, "/tisch/2"))["tisch"] == "2.1"
    assert (
        post(
            kellner, "/kellner/2/kassieren", data={"gast": alt, "art": "bar"}
        ).status_code
        == 409
    )
    r = post(
        kellner,
        "/kellner/2/kassieren",
        data={"gast": rechnungen(kellner, 2), "art": "karte"},
    )
    assert post(kellner, r.location, data={"aktion": "freigeben"}).status_code == 303
    assert post(kellner, r.location, data={"aktion": "bestaetigen"}).status_code == 409
    assert bestelle(invited, ticket(invited, "/tisch/2"))["tisch"] == "2.1"
    assert (
        post(chef, "/chef-tische", data={"anzahl": 1, "bar": "on"}).status_code == 409
    )
    assert (
        post(chef, "/chef-tische", data={"anzahl": 2, "bar": "on"}).status_code == 302
    )
    assert (
        post(
            kellner,
            "/kellner/2/kassieren",
            data={"gast": rechnungen(kellner, 2), "art": "karte"},
        ).status_code
        == 400
    )


def test_berechtigungen_fremde_tickets_und_bonuspunkte(env):
    einrichten(env)
    a = env["app"].test_client()
    b = env["app"].test_client()
    assert a.get("/kellner").status_code == 302 and a.get("/kueche").status_code == 302
    assert a.get("/chef-tische").status_code == 302
    assert a.get("/tisch/9").status_code == 404
    login(a, env, "customer")
    info = ticket(a, "/tisch/5")
    assert post(b, "/api/bestellung", json=warenkorb(info)).status_code == 403
    assert post(a, "/api/bestellung", json=warenkorb("ungültig")).status_code == 403
    res = bestelle(a, info)
    login(b, env, "staff")
    for route in ["bezahlt", "sumup/start", "sumup/abbrechen", "stornieren"]:
        assert (
            post(b, "/api/bestellung/" + res["token"] + "/" + route).status_code == 409
        )
    r = post(b, "/kellner/5/kassieren", data={"gast": rechnungen(b), "art": "bar"})
    for _ in range(2):
        assert post(b, r.location, data={"aktion": "bestaetigen"}).status_code == 303
    assert sql(
        env, "SELECT count(*),sum(punkte) FROM punkte_bewegungen", fetch=True
    ) == [(1, 12)]
    assert post(b, f"/kueche/{res['bestellung_id']}/fertig").status_code == 303
    assert "Alle Bons sind abgearbeitet" in b.get("/kueche").text
    assert sql(env, "SELECT status FROM druckauftraege", fetch=True) == [("BEREIT",)]


def test_gleichzeitige_bestellungen_und_kassierer(env):
    einrichten(env)
    clients = [env["app"].test_client() for _ in range(4)]
    codes = [ticket(c, "/tisch/5") for c in clients]
    barrier = Barrier(4)

    def submit(pair):
        c, code = pair
        barrier.wait(10)
        return bestelle(c, code)["tisch"]

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(submit, zip(clients, codes))) == [
            "5.1",
            "5.2",
            "5.3",
            "5.4",
        ]
    for c in clients[:2]:
        login(c, env, "staff")
    guests = rechnungen(clients[0])
    barrier = Barrier(2)

    def reserve(c):
        barrier.wait(10)
        return post(
            c, "/kellner/5/kassieren", data={"gast": guests, "art": "bar"}
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(reserve, clients[:2])) == [303, 409]


def test_aktivierung_oeffnungszeiten_und_gastwechsel(env, monkeypatch):
    customer = env["app"].test_client()
    waiter = env["app"].test_client()
    login(waiter, env, "staff")
    assert customer.get("/tisch").status_code == 404
    assert (
        post(waiter, "/chef-tische", data={"anzahl": 3, "bar": "on"}).status_code == 401
    )
    einrichten(env)
    first = env["app"].test_client()
    assert bestelle(first, ticket(first, "/tisch/5"))["tisch"] == "5.1"
    key = sql(env, "SELECT zugang FROM tisch_gaeste", fetch=True)[0][0]
    assert post(customer, "/tisch/teilen/" + key).status_code == 302
    assert bestelle(customer, ticket(customer, "/tisch/5"))["tisch"] == "5.1"
    assert post(customer, "/tisch/5/einzeln").status_code == 303
    code = ticket(customer, "/tisch/5")
    assert bestelle(customer, code)["tisch"] == "5.2"
    monkeypatch.setattr(
        env["module"],
        "aktueller_bestellstatus",
        lambda: {"offen": False, "ruhetag": True, "naechste_oeffnung": None},
    )
    assert post(customer, "/api/bestellung", json=warenkorb(code)).status_code == 403
    assert bestelle(waiter, ticket(waiter, "/kellner/5/bestellen"))["tisch"] == "5.3"
