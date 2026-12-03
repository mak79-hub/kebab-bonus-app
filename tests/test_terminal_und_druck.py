from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock
import sys

import pytest

import drucker_agent as agent
from test_readiness import login, order, post, sql


def offene_zahlung(env, monkeypatch):
    client = env["app"].test_client()
    login(client, env, "staff")
    token = post(client, "/api/bestellung", json=order()).json["token"]
    sql(env, """UPDATE bestellungen SET zahlungsart='SUMUP', sumup_status='PENDING',
                sumup_checkout_id='checkout-a', sumup_reader_id='reader-monitor-2' WHERE token=%s""", (token,))
    provider = Mock(return_value={"data": {"checkout_id": "checkout-a", "status": "pending"}})
    monkeypatch.setattr(env["module"], "sumup_anfrage", provider)
    monkeypatch.setattr(env["module"], "SUMUP_READER_ID", "reader-theke")
    return client, "/api/bestellung/" + token, provider


@pytest.mark.parametrize("schluss", ["failed", "cancelled", "successful"])
def test_abbruch_wartet_auf_richtiges_terminal_und_endstatus(env, monkeypatch, schluss):
    c, path, provider = offene_zahlung(env, monkeypatch)
    for _ in range(2):
        assert post(c, path + "/sumup/abbrechen", json={"checkout_id": "checkout-a"}).json["status"] == "CANCEL_REQUESTED"
    writes = [call.args[1] for call in provider.call_args_list if call.args[0] == "POST"]
    assert len(writes) == 1 and writes[0].endswith("/readers/reader-monitor-2/terminate")
    assert post(c, path + "/bezahlt").status_code == 409
    assert post(c, path + "/stornieren").status_code == 409
    assert post(c, path + "/sumup/start").json["status"] == "CANCEL_REQUESTED"
    assert c.get(path + "/sumup/status").json["status"] == "CANCEL_REQUESTED"
    provider.return_value = {"data": {"status": schluss, "checkout_id": "checkout-a",
                                      "total_amount": {"value": 1250, "currency": "EUR"}}}
    assert c.get(path + "/sumup/status").json["status"] == ("SUCCESS" if schluss == "successful" else schluss.upper())
    assert post(c, path + "/bezahlt").status_code == 200
    assert sql(env, "SELECT zahlungsart FROM bestellungen", fetch=True) == [("SUMUP" if schluss == "successful" else "BAR",)]


def test_abbruch_verwirft_falsche_kennung_reader_und_ausfall(env, monkeypatch):
    c, path, provider = offene_zahlung(env, monkeypatch)
    def cancel(checkout="checkout-a"):
        return post(c, path + "/sumup/abbrechen", json={"checkout_id": checkout})
    assert cancel("aelterer-checkout").status_code == 409
    provider.assert_not_called()
    provider.return_value = {"data": {"status": "failed", "checkout_id": "andere-bestellung"}}
    assert cancel().status_code == 502
    provider.side_effect = OSError("offline")
    assert cancel().status_code == 502
    sql(env, "UPDATE bestellungen SET sumup_reader_id=NULL")
    assert cancel().status_code == 409
    assert not any(call.args[0] == "POST" for call in provider.call_args_list)
    assert sql(env, "SELECT zahlungsart,sumup_status FROM bestellungen", fetch=True) == [("SUMUP","PENDING")]


def test_zweite_bestellung_kann_belegtes_terminal_nicht_starten(env, monkeypatch):
    c, path, provider = offene_zahlung(env, monkeypatch)
    monkeypatch.setattr(env["module"], "sumup_konfiguration", lambda **kwargs: [])
    token = post(c, "/api/bestellung", json=order()).json["token"]
    sql(env, "UPDATE bestellungen SET sumup_reader_id='reader-monitor-2' WHERE token=%s", (token,))
    assert post(c, "/api/bestellung/" + token + "/sumup/start").status_code == 409
    provider.assert_not_called()


def test_druckuebernahme_parallel_rueckmeldung_und_wiederholung(env, monkeypatch):
    monkeypatch.setattr(env["module"], "PRINT_AGENT_TOKEN", "test-agent")
    c = env["app"].test_client()
    token = post(c, "/api/bestellung", json=order()).json["token"]
    headers = {"X-Print-Agent-Token": "test-agent"}
    path = "/api/druckauftraege/uebernehmen"
    assert c.get("/api/druckauftraege", headers=headers).status_code == 426
    assert c.post(path).status_code in (401, 403)
    barrier = Barrier(2)
    def claim(_):
        with env["app"].test_client() as device:
            barrier.wait(timeout=10)
            return device.post(path, headers=headers).json["auftrag"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = list(pool.map(claim, range(2)))
    assert jobs.count(None) == 1
    job = next(item for item in jobs if item)
    prefix = "/api/druckauftraege/" + str(job["id"])
    login(c, env, "staff")
    def ack(key, status):
        return c.post(prefix + "/status", headers=headers, json={"status": status, "schluessel": key})
    assert post(c, prefix + "/wiederholen").status_code == 409
    assert ack("fremd", "GEDRUCKT").status_code == 409
    sql(env, "UPDATE druckauftraege SET uebernommen_am=now()-interval '6 minutes'")
    assert c.post(path, headers=headers).json["auftrag"] is None
    assert c.get("/api/theke/bestellungen").json["bestellungen"][0]["wiederholbarer_druckauftrag"] == job["id"]
    assert post(c, prefix + "/wiederholen").status_code == 200
    neu = c.post(path, headers=headers).json["auftrag"]
    assert neu["schluessel"] != job["schluessel"]
    assert ack(job["schluessel"], "GEDRUCKT").status_code == 409
    assert ack(neu["schluessel"], "GEDRUCKT").status_code == 200
    assert ack(neu["schluessel"], "GEDRUCKT").status_code == 200
    assert ack(neu["schluessel"], "FEHLER").status_code == 409
    assert sql(env, "SELECT status,versuche FROM druckauftraege", fetch=True) == [("GEDRUCKT",2)]
    assert post(c, "/api/bestellung/" + token + "/stornieren").status_code == 200
    assert post(c, prefix + "/wiederholen").status_code == 409


def test_agent_wiederholt_nur_status_nach_verlorener_antwort(monkeypatch):
    printer, report = Mock(), Mock(side_effect=[TimeoutError(), {}])
    monkeypatch.setattr(agent, "drucken", printer)
    monkeypatch.setattr(agent, "api", report)
    monkeypatch.setattr(agent.time, "sleep", lambda _: None)
    agent.bearbeite_auftrag({"id": 1, "payload": {}, "schluessel": "einmal"})
    printer.assert_called_once()
    assert report.call_count == 2 and report.call_args_list[0] == report.call_args_list[1]
    assert report.call_args.args[2]["status"] == "GEDRUCKT"


@pytest.mark.parametrize("partial", [False, True])
def test_windows_usb_raw_druck(monkeypatch, partial):
    spool = Mock()
    spool.WritePrinter.side_effect = lambda handle, data: len(data) - int(partial)
    monkeypatch.setitem(sys.modules, "win32print", spool)
    monkeypatch.setattr(agent.sys, "platform", "win32")
    monkeypatch.setattr(agent, "PRINT_MODE", "escpos_usb")
    monkeypatch.setattr(agent, "PRINTER_NAME", "Epson-Test")
    if partial:
        with pytest.raises(OSError):
            agent.drucken("Küche 5 €")
        spool.AbortPrinter.assert_called_once()
    else:
        agent.drucken("Küche 5 €")
        spool.EndDocPrinter.assert_called_once()
    spool.OpenPrinter.assert_called_once_with("Epson-Test")
    assert spool.StartDocPrinter.call_args.args[2][2] == "RAW"
    data = spool.WritePrinter.call_args.args[1]
    assert "Küche 5 €".encode("cp858") in data and data.endswith(b"\x1dV\x00")
    spool.ClosePrinter.assert_called_once()


def test_linux_usb_schreibt_vollstaendigen_bon(monkeypatch):
    import os
    import pty
    import tty
    master, slave = pty.openpty()
    try:
        tty.setraw(slave)
        monkeypatch.setattr(agent, "PRINT_MODE", "escpos_usb")
        monkeypatch.setattr(agent, "PRINTER_DEVICE", os.ttyname(slave))
        agent.drucken("Döner")
        data = os.read(master, 2048)
        assert data.startswith(b"\x1b@") and "Döner".encode("cp858") in data and data.endswith(b"\x1dV\x00")
    finally:
        os.close(slave)
        os.close(master)
