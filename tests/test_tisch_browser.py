"""Mobilbrowser, Gastbestellung, Kamera-QR und Kartenterminal mit Testdaten."""

import os
import shutil
import threading
import base64

import pytest
from werkzeug.serving import make_server

from test_readiness import login, sql


@pytest.mark.skipif(
    os.environ.get("RUN_BROWSER_TESTS") != "1", reason="Browser abgewählt"
)
def test_tisch_vom_qr_bis_zum_gemeinsamen_kassieren(env):
    from playwright.sync_api import sync_playwright, expect

    chef = env["app"].test_client()
    login(chef, env, "chef")
    personal = env["app"].test_client()
    login(personal, env, "staff")
    server = make_server("127.0.0.1", 0, env["app"], threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = "http://localhost:" + str(server.server_port)
    try:
        with sync_playwright() as p:
            executable = shutil.which("google-chrome") or shutil.which("chromium")
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox"],
                **({"executable_path": executable} if executable else {}),
            )
            manager = browser.new_page()
            manager.context.add_cookies(
                [{"name": "session", "value": chef.get_cookie("session").value, "url": origin}]
            )
            manager.goto(origin + "/chef-dashboard")
            manager.get_by_role("link", name="Tische & QR-Codes", exact=True).click()
            expect(manager).to_have_url(origin + "/chef-tische")
            anzahl = manager.get_by_label("Anzahl der Tische")
            expect(anzahl).to_have_value("0")
            anzahl.fill("8")
            manager.get_by_label("Gerätename für das Personal").fill("VR-Terminal")
            manager.get_by_role("button", name="Speichern", exact=True).click()
            expect(manager.get_by_text("Einstellungen gespeichert.", exact=True)).to_be_visible()
            manager.close()
            qr = chef.get("/chef-tische/qr/5.png", base_url=origin)
            page = browser.new_page(viewport={"width": 390, "height": 844})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(origin + "/tisch")
            page.get_by_label("Tischnummer").fill("5")
            page.get_by_role("button", name="Tisch öffnen").click()

            def essen():
                page.locator(".category-tile").filter(
                    has_text="Döner Sandwich"
                ).first.click()
                page.locator(".product-card").filter(
                    has_text="Döner Sandwich Steak"
                ).first.click()
                page.locator(".variant-btn").filter(has_text="Classic").click()
                page.locator("#addToCartBtn").click()
                page.get_by_role("button", name="Zum Warenkorb").click()
                page.locator("#checkoutButton").click()
                expect(page.locator("#successModal")).to_have_class(
                    "success-overlay show"
                )
                expect(page.locator("#orderNumber")).to_have_text("5.1")
                page.get_by_role(
                    "button", name="Zurück zum Tisch · nachbestellen"
                ).click()

            essen()
            essen()
            expect(page.get_by_text("25,00 € offen", exact=False).first).to_be_visible()
            waiter = browser.new_page(viewport={"width": 390, "height": 844})
            waiter.on("pageerror", lambda e: errors.append(str(e)))
            waiter.context.add_cookies(
                [
                    {
                        "name": "session",
                        "value": personal.get_cookie("session").value,
                        "url": origin,
                    }
                ]
            )
            waiter.goto(origin + "/kellner")
            # Exercise the actual decoder and scanner routing with a synthetic
            # camera stream. Supply a QR for the exact origin used on the phone.
            assert qr.data.startswith(b"\x89PNG")
            waiter.evaluate(
                """async src => {
                const img = new Image(); img.src=src; await img.decode();
                const c=document.createElement('canvas'); c.width=c.height=480;
                const ctx=c.getContext('2d'); ctx.imageSmoothingEnabled=false;
                const draw=()=>ctx.drawImage(img,0,0,480,480);
                draw(); setInterval(draw,100);
                navigator.mediaDevices.getUserMedia=async()=>c.captureStream(10);
            }""",
                "data:image/png;base64," + base64.b64encode(qr.data).decode(),
            )
            waiter.get_by_role("button", name="Tisch-QR scannen").click()
            expect(waiter).to_have_url(origin + "/kellner/5", timeout=15000)
            waiter.get_by_role("button", name="Alle offenen Gäste wählen").click()
            expect(waiter.locator("#summe")).to_contain_text("25,00")
            waiter.get_by_role("button", name="Mit VR-Terminal kassieren").click()
            waiter.get_by_role("button", name="Kartenzahlung erfolgreich").click()
            expect(
                waiter.get_by_role("heading", name="Zahlung abgeschlossen")
            ).to_be_visible()
            waiter.goto(origin + "/kueche")
            expect(waiter.locator("#kuechenbons article")).to_have_count(2)
            waiter.get_by_role("button", name="Fertig zubereitet").first.click()
            expect(waiter.locator("#kuechenbons article")).to_have_count(1)
            assert sql(
                env,
                "SELECT count(*) FROM bestellungen WHERE status='BEZAHLT'",
                fetch=True,
            ) == [(2,)]
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        thread.join()
