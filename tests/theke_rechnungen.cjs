const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.join(__dirname, '..');
const context = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(root, 'static/theke-rechnungen.js'), 'utf8'), context);
const ticket = (id, guest, amount, status = 'WARTET_AUF_ZAHLUNG') => ({
    internalId: String(id), visibleNumber: id, token: 'token-' + id,
    tisch: guest ? 2 : null, platz: 1, tisch_gast_id: guest,
    Gesamtbetrag: amount, status, items: [{produkt_name: 'Artikel ' + id}],
    erstellt_am: '2026-12-03T12:00:00', punkte: 0
});

test('Nachbestellung ergibt eine Gastrechnung mit allen Artikeln; Küchenaufträge bleiben unverändert', () => {
    const source = [ticket(101, 42, 4300), ticket(1001, 42, 300), ticket(102, 43, 700), ticket(103, null, 900)];
    const before = JSON.stringify(source);
    const bills = context.thekenRechnungen(source);
    assert.equal(bills.length, 3);
    assert.equal(bills[0].Gesamtbetrag, 4600);
    assert.equal(bills[0].items.length, 2);
    assert.equal(bills[0].bestellauftraege[1].nummer, 1001);
    assert.equal(JSON.stringify(source), before);
});

test('Gleiche Platznummer bei neuem Besuch wird nicht mit altem Konto vermischt', () => {
    const bills = context.thekenRechnungen([ticket(100, 40, 1000, 'BEZAHLT'), ticket(101, 42, 4300)]);
    assert.equal(bills.length, 2);
    assert.equal(bills[1].Gesamtbetrag, 4300);
});

test('Bezahlte Tischrechnung verschwindet aus Warteliste und geöffnetem Detail', () => {
    const html = fs.readFileSync(path.join(root, 'templates/theke.html'), 'utf8');
    const elements = {};
    let closed = false;
    Object.assign(context, {
        document: {getElementById: id => elements[id] ||= {}},
        STATUS: {BEZAHLT: 'BEZAHLT', STORNIERT: 'STORNIERT'},
        orders: [ticket(100, 40, 1000, 'BEZAHLT')], currentOrderId: '100',
        closeOrderDetail: () => { closed = true; },
        renderQueueRow: o => '#' + o.visibleNumber,
    });
    vm.runInContext(html.slice(html.indexOf('function renderOrders()'), html.indexOf('function isBonusOrder(')), context);
    vm.runInContext(html.slice(html.indexOf('function renderActiveDetail()'), html.indexOf('function findAndOpenOrder()')), context);
    context.renderOrders();
    assert.match(elements.ordersContainer.innerHTML, /Keine Bestellungen/);
    assert.equal(elements.badgeOpen.textContent, '0 offen');
    assert.equal(closed, true);
    context.orders.push(ticket(101, 42, 4300));
    context.renderOrders();
    assert.equal(elements.ordersContainer.innerHTML, '#101');
});
