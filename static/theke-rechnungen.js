/* Kitchen tickets stay separate; the counter groups open tickets by guest account. */
function thekenRechnungen(tickets) {
    var result = [];
    var accounts = new Map();
    tickets.forEach(function(ticket) {
        if (!ticket.tisch_gast_id || ticket.status !== 'WARTET_AUF_ZAHLUNG') {
            result.push(ticket);
            return;
        }
        var key = String(ticket.tisch_gast_id);
        var bill = accounts.get(key);
        if (!bill) {
            bill = Object.assign({}, ticket, {
                items: [], Gesamtbetrag: 0, punkte: 0, bestellauftraege: []
            });
            accounts.set(key, bill);
            result.push(bill);
        }
        bill.items = bill.items.concat(ticket.items || []);
        bill.Gesamtbetrag += ticket.Gesamtbetrag;
        bill.punkte += ticket.punkte || 0;
        bill.bestellauftraege.push({nummer: ticket.visibleNumber, token: ticket.token, id: ticket.internalId});
        if (bill.bestellauftraege.length > 1) {
            // A grouped bill cannot retry just one of its kitchen tickets.
            bill.wiederholbarer_druckauftrag = null;
        }
    });
    return result;
}
