"""Test del parser del portale, senza Home Assistant.

Il campione in fixtures/storico.html riprende la struttura reale di
StoricoConsumi.aspx con dati inventati.
"""

import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("mysal_api", ROOT / "custom_components" / "mysal" / "api.py")
api = importlib.util.module_from_spec(_spec)
sys.modules["mysal_api"] = api
_spec.loader.exec_module(api)

PAGE = (Path(__file__).parent / "fixtures" / "storico.html").read_text(encoding="utf-8")


def test_contratto():
    assert api.parse_history(PAGE).contract == "1234567890"


def test_consumi_in_ordine_cronologico():
    h = api.parse_history(PAGE)
    assert [c.start for c in h.consumptions] == [
        date(2026, 6, 1),
        date(2026, 6, 23),
        date(2026, 7, 1),
        date(2026, 8, 1),
        date(2026, 8, 24),
        date(2026, 12, 1),
    ]
    assert h.consumptions[0].volume == 1234  # separatore delle migliaia
    assert h.consumptions[2].end == date(2026, 7, 31)
    assert h.consumptions[2].kind == "Reale"


def test_ultimo_reale_e_corrente():
    h = api.parse_history(PAGE)
    assert h.last_real_consumption.start == date(2026, 8, 1)
    assert h.last_real_consumption.volume == 17
    assert h.current_consumption.kind == "Stimata"
    assert not h.current_consumption.is_real


def test_letture_e_cambio_contatore():
    h = api.parse_history(PAGE)
    assert [(r.day, r.meter, r.value) for r in h.readings] == [
        (date(2024, 8, 25), "OLDMETER01", 1215),
        (date(2024, 10, 24), "OLDMETER01", 1239),
        (date(2024, 10, 24), "NEWMETER001", 0),
        (date(2026, 8, 24), "NEWMETER001", 250),
    ]
    assert h.readings[0].kind == "Autolettura"
    assert h.readings[2].bill is None
    assert h.last_reading.value == 250
    assert h.last_reading.bill == "90000002"


def test_form_come_lo_invia_il_browser():
    fields, submits = api.parse_form(PAGE)
    assert fields["__TRN_VIEWSTATE"] == "ABC123"
    assert fields["__EVENTVALIDATION"] == "EV&456"
    assert fields["ctl00$MainContent$HistoricalConsumptionList1$rdRange"] == "12"
    assert fields["ctl00$MainContent$HistoricalConsumptionList1$ddlMonth"] == "11"
    assert fields["ctl00$MainContent$HistoricalConsumptionList1$ddlYear"] == "2026"
    assert fields["ctl00$LoginBox2$txtContentCom"] == "ciao"
    assert "ctl00$LoginBox2$twsCheck$btnPostBack" in submits
    assert "ctl00$LoginBox2$twsCheck$btnPostBack" not in fields
    assert "outside" not in fields
    # dopo il <form> annidato i campi del form principale ci sono ancora
    assert fields["ctl00$MainContent$HistoricalConsumptionList1$hdCODCVE"] == "1234567890"
    assert "ctl00$LoginBox2$destinatariocom" in fields
    assert "destinatariocom" not in fields


def test_pagina_di_login_riconosciuta():
    assert api._is_login_page("https://utenti.sal.lo.it/RetiVendita/Pages/Login.aspx?x=1", "")
    assert not api._is_login_page("https://utenti.sal.lo.it/RetiVendita/Pages/StoricoConsumi.aspx", PAGE)


BILLS_PAGE = (Path(__file__).parent / "fixtures" / "bollette.html").read_text(encoding="utf-8")


def test_bollette():
    bills = api.parse_bills(BILLS_PAGE)
    assert [b.number for b in bills] == ["90000001", "90000002", "90000003"]
    last = bills[-1]
    assert last.issued == date(2026, 9, 29)
    assert last.due == date(2026, 10, 27)
    assert last.last_month == date(2026, 8, 1)
    assert last.amount == 1159.5
    assert last.paid is True
    assert bills[1].paid is False
    assert bills[0].paid is None and bills[0].due is None
    assert bills[0].last_month == date(2025, 12, 1)  # mese con l'iniziale maiuscola


def test_link_archivio_bollette():
    assert (
        api.parse_bills_link(BILLS_PAGE)
        == "https://utenti.sal.lo.it/RetiVendita/Pages/Bollette.aspx?v=TOKEN%2bABC%3d&x=1"
    )
    assert api.parse_bills_link(PAGE) is None


def _monthly(year_month_volume):
    out = []
    for y, m, v in year_month_volume:
        start = date(y, m, 1)
        end = api.add_months(start, 1) - timedelta(days=1)
        out.append(api.Consumption(start, end, v, "Reale"))
    return out


def _bill(number, y, m, amount):
    return api.Bill(number, date(y, m, 28), None, date(y, m, 1), amount, True)


# consumi da agosto 2025 a dicembre 2026, 10 m³ al mese
CONSUMI = _monthly([(2025, m, 10) for m in range(8, 13)] + [(2026, m, 10) for m in range(1, 13)])


def test_bollette_abbinate_ai_mesi():
    bills = [
        _bill("A", 2025, 4, 50),  # inizio ignoto: fuori
        _bill("B", 2025, 8, 60),  # mag-ago 2025: mancano i consumi di maggio-luglio, fuori
        _bill("C", 2025, 12, 100),  # set-dic 2025
        _bill("D", 2026, 4, 80),  # gen-apr 2026
        _bill("E", 2026, 8, 120),  # mag-ago 2026
        _bill("F", 2026, 8, -20),  # nota di credito sulla stessa competenza
    ]
    h = api.History("1", CONSUMI, [], bills)
    periods = api.billed_periods(h)
    assert [(p.first_month, p.last_month, p.amount, p.volume, p.bills) for p in periods] == [
        (date(2025, 9, 1), date(2025, 12, 1), 100, 40, ("C",)),
        (date(2026, 1, 1), date(2026, 4, 1), 80, 40, ("D",)),
        (date(2026, 5, 1), date(2026, 8, 1), 100, 40, ("E", "F")),
    ]
    assert periods[0].price == 2.5
    assert periods[1].covers(date(2026, 4, 30)) and not periods[1].covers(date(2026, 5, 1))

    avg = api.average_cost(h, 12)
    assert (avg.first_month, avg.last_month, avg.amount, avg.volume) == (
        date(2025, 9, 1),
        date(2026, 8, 1),
        280,
        120,
    )
    assert avg.price == 280 / 120
    assert avg.bills == ("C", "D", "E", "F")

    short = api.average_cost(h, 4)
    assert short.bills == ("E", "F") and short.price == 2.5


def test_costo_senza_bollette_abbinabili():
    assert api.average_cost(api.History("1", CONSUMI, [], [])) is None
    assert api.average_cost(api.History("1", CONSUMI, [], [_bill("A", 2026, 8, 10)])) is None
    two = [_bill("A", 2026, 4, 10), _bill("B", 2026, 8, 10)]
    assert api.average_cost(api.History("1", [], [], two)) is None


HOME_PAGE = (Path(__file__).parent / "fixtures" / "cruscotto.html").read_text(encoding="utf-8")


def test_pagamenti_dal_cruscotto():
    p = api.parse_payments(HOME_PAGE)
    assert (p.expiring_count, p.expired_count, p.balance) == (1, 1, 248.3)
    assert api._link(HOME_PAGE, "MainContent_lnkExpiring").endswith("Bollette.aspx?v=INSCAD%3d")
    assert api._link(HOME_PAGE, "MainContent_lnkExpire").endswith("Bollette.aspx?v=SCAD%3d")
    assert api.parse_payments(PAGE) is None


def test_stato_pagamenti():
    today = date(2026, 11, 1)
    paid = api.Payments(0, 0, 0.0)
    assert paid.status(today) == "pagate" and paid.amount_due == 0 and paid.next_due is None

    a = api.Bill("A", date(2026, 9, 29), date(2026, 10, 27), date(2026, 8, 1), 159.0, None)
    b = api.Bill("B", date(2026, 10, 15), date(2026, 11, 20), date(2026, 9, 1), 20.5, None)
    due = api.Payments(1, 0, 20.5, [b])
    assert due.status(today) == "da_pagare" and due.amount_due == 20.5 and due.next_due is b

    # scaduta perché la data è passata, anche se il portale non l'ha ancora contata
    late = api.Payments(2, 0, 179.5, [a, b])
    assert late.status(today) == "scaduta" and late.amount_due == 179.5 and late.next_due is a
    assert api.Payments(0, 1, None).status(today) == "scaduta"


def _client_with_pages(pages):
    import asyncio

    client = api.MySalClient(session=None, username="u", password="p")
    client._home = HOME_PAGE
    requested = []

    async def fake_get(url):
        requested.append(url)
        return url, pages[url.rsplit("v=", 1)[-1]]

    client._get = fake_get
    return client, requested, asyncio.run


def test_bollette_da_pagare_dalle_liste():
    # "In scadenza" contiene la bolletta 90000003, "Scaduti" la 90000002
    one, two = BILLS_PAGE.split('<div class="container">')[1:3]
    head = '<html><body><form id="form1"><div class="table-responsive"><div class="container">'
    pages = {"ARCH%3d": BILLS_PAGE, "INSCAD%3d": head + one, "SCAD%3d": head + two}
    client, requested, run = _client_with_pages(pages)
    bills, payments = run(client._fetch_billing())
    assert len(bills) == 3 and len(requested) == 3
    assert [b.number for b in payments.unpaid] == ["90000002", "90000003"]  # per scadenza
    assert payments.expired_numbers == {"90000002"}
    assert payments.amount_due == 1249.5
    assert payments.next_due.number == "90000002"
    assert payments.status(date(2026, 6, 1)) == "scaduta"


def test_niente_da_pagare_non_apre_le_liste():
    home = HOME_PAGE.replace('title="1">1<', 'title="0">0<')
    client, requested, run = _client_with_pages({"ARCH%3d": BILLS_PAGE})
    client._home = home
    bills, payments = run(client._fetch_billing())
    assert len(requested) == 1
    assert payments.status(date(2026, 6, 1)) == "pagate" and payments.unpaid == []


def test_pagina_sconosciuta():
    import pytest

    with pytest.raises(api.MySalError):
        api.parse_history("<html><body>Manutenzione</body></html>")


def _client_failing_with(error):
    import asyncio

    client = api.MySalClient(session=None, username="u", password="p")
    client._home = HOME_PAGE

    async def fail(*_args, **_kwargs):
        raise error

    client._request = fail
    return client, asyncio.run


def _http_error(token="SEGRETO"):
    from yarl import URL

    import aiohttp

    url = URL(f"https://utenti.sal.lo.it/RetiVendita/Pages/Bollette.aspx?v={token}")
    info = aiohttp.RequestInfo(url, "GET", {}, url)
    return aiohttp.ClientResponseError(info, (), status=500, message="Internal Server Error")


def test_errore_http_sulle_bollette_non_scrive_il_token(caplog):
    error = _http_error()
    assert "SEGRETO" in str(error)  # il testo di aiohttp contiene l'URL
    client, run = _client_failing_with(error)
    with caplog.at_level("WARNING"):
        assert run(client._fetch_billing()) == ([], None)
    assert "SEGRETO" not in caplog.text
    assert "ClientResponseError (HTTP 500)" in caplog.text


def test_timeout_sulle_bollette_lascia_valido_lo_storico():
    client, run = _client_failing_with(TimeoutError())
    assert run(client._fetch_billing()) == ([], None)


def test_errori_di_rete_nel_login_senza_url_ne_catena():
    import pytest

    for error in (_http_error(), TimeoutError()):
        client, run = _client_failing_with(error)
        client._session = type("S", (), {"cookie_jar": type("J", (), {"clear": lambda self: None})()})()
        with pytest.raises(api.MySalError) as info:
            run(client.login())
        assert "SEGRETO" not in str(info.value)
        assert info.value.__cause__ is None and info.value.__suppress_context__
        assert type(error).__name__ in str(info.value)
