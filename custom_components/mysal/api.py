"""Client del portale MySAL (Società Acqua Lodigiana).

Il portale è un'applicazione ASP.NET WebForms: non espone un'API per lo
storico, quindi il client fa login col form, apre la pagina dello storico
consumi e ne legge l'HTML. Il cambio di periodo (6/12/24/36 mesi) è un
postback del form.

Questo modulo non dipende da Home Assistant, così si può provare e testare
da solo.
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from html.parser import HTMLParser

import aiohttp

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://utenti.sal.lo.it/RetiVendita/Pages/"
LOGIN_URL = BASE_URL + "Login.aspx"
STORICO_URL = BASE_URL + "StoricoConsumi.aspx"

_PREFIX = "MainContent_HistoricalConsumptionList1_"
_RANGE_FIELD = "ctl00$MainContent$HistoricalConsumptionList1$rdRange"
# Indice del radio button nel controllo rdRange per ciascun periodo.
_RANGE_INDEX = {6: 0, 12: 1, 24: 2, 36: 3}

_TIMEOUT = aiohttp.ClientTimeout(total=60)

# Errori di rete: aiohttp solleva TimeoutError (non un ClientError) quando scade _TIMEOUT.
_NETWORK_ERRORS = (aiohttp.ClientError, TimeoutError)


def _describe(err: BaseException) -> str:
    """Tipo e stato HTTP di un errore di rete, senza l'URL.

    Il testo di ClientResponseError contiene l'URL completo, e quelli delle
    pagine bollette portano nel parametro `v` un token di sessione: non deve
    finire nei log, che spesso vengono incollati nelle segnalazioni.
    """
    status = getattr(err, "status", None)
    return f"{type(err).__name__} (HTTP {status})" if status else type(err).__name__
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; HomeAssistant-MySAL)",
    "Accept-Language": "it-IT,it;q=0.9",
}


class MySalError(Exception):
    """Errore generico nel dialogo col portale."""


class MySalAuthError(MySalError):
    """Credenziali rifiutate o sessione non valida."""


@dataclass(frozen=True)
class Consumption:
    """Un periodo dello storico consumi."""

    start: date
    end: date
    volume: float  # m³
    kind: str  # "Reale", "Stimata", ...

    @property
    def is_real(self) -> bool:
        return self.kind.strip().lower() == "reale"


@dataclass(frozen=True)
class Reading:
    """Una lettura validata del contatore."""

    day: date
    meter: str
    value: float  # m³, totalizzatore del contatore
    kind: str  # "Lettura Effettiva", "Autolettura", ...
    bill: str | None


@dataclass(frozen=True)
class Bill:
    """Una bolletta dell'archivio."""

    number: str
    issued: date
    due: date | None
    last_month: date  # primo giorno dell'ultimo mese di consumi fatturato
    amount: float  # €
    paid: bool | None


@dataclass(frozen=True)
class Payments:
    """Situazione dei pagamenti come la mostra il Cruscotto."""

    expiring_count: int  # bollette "In scadenza" (da pagare, non ancora scadute)
    expired_count: int  # bollette "Scaduti"
    balance: float | None  # saldo contabile, €
    unpaid: list[Bill] = field(default_factory=list)  # quelle da pagare, per scadenza
    expired_numbers: frozenset[str] = frozenset()

    @property
    def has_unpaid(self) -> bool:
        return self.expiring_count + self.expired_count > 0 or bool(self.unpaid)

    @property
    def amount_due(self) -> float:
        return round(sum(b.amount for b in self.unpaid), 2)

    @property
    def next_due(self) -> Bill | None:
        dated = [b for b in self.unpaid if b.due]
        return min(dated, key=lambda b: b.due) if dated else None

    def is_expired(self, bill: Bill, today: date) -> bool:
        return bill.number in self.expired_numbers or (bill.due is not None and bill.due < today)

    def status(self, today: date) -> str:
        """'pagate', 'da_pagare' o 'scaduta'."""
        if self.expired_count or any(self.is_expired(b, today) for b in self.unpaid):
            return "scaduta"
        return "da_pagare" if self.has_unpaid else "pagate"


@dataclass(frozen=True)
class History:
    """Quello che il portale mostra nella pagina dello storico."""

    contract: str
    consumptions: list[Consumption]  # dal più vecchio al più recente
    readings: list[Reading]  # dalla più vecchia alla più recente
    bills: list[Bill] = field(default_factory=list)  # dalla più vecchia alla più recente
    payments: Payments | None = None

    @property
    def last_bill(self) -> Bill | None:
        return self.bills[-1] if self.bills else None

    @property
    def last_reading(self) -> Reading | None:
        return self.readings[-1] if self.readings else None

    @property
    def last_real_consumption(self) -> Consumption | None:
        real = [c for c in self.consumptions if c.is_real]
        return real[-1] if real else None

    @property
    def current_consumption(self) -> Consumption | None:
        return self.consumptions[-1] if self.consumptions else None


# --------------------------------------------------------------------------
# Costo al m³ dalle bollette
# --------------------------------------------------------------------------


def add_months(day: date, months: int) -> date:
    """Primo giorno del mese che sta `months` mesi dopo quello di `day`."""
    y, m = divmod(day.month - 1 + months, 12)
    return date(day.year + y, m + 1, 1)


@dataclass(frozen=True)
class BilledPeriod:
    """I mesi fatturati da una bolletta (o da più bollette con la stessa competenza)."""

    first_month: date
    last_month: date
    amount: float  # €
    volume: float  # m³ consumati in quei mesi, secondo lo storico attuale
    bills: tuple[str, ...]

    @property
    def months(self) -> int:
        return (
            (self.last_month.year - self.first_month.year) * 12
            + self.last_month.month
            - self.first_month.month
            + 1
        )

    @property
    def price(self) -> float | None:
        return self.amount / self.volume if self.volume > 0 else None

    def covers(self, day: date) -> bool:
        return self.first_month <= day < add_months(self.last_month, 1)


def billed_periods(history: History) -> list[BilledPeriod]:
    """Abbina le bollette ai consumi dei mesi che fatturano.

    Una bolletta fattura i mesi dopo l'ultima competenza della bolletta
    precedente, fino alla propria. La più vecchia non ha un inizio noto e
    resta fuori, come quelle che coprono mesi di cui lo storico non ha i
    consumi.
    """
    if not history.consumptions:
        return []
    by_month: dict[date, list[Bill]] = {}
    for bill in history.bills:
        by_month.setdefault(bill.last_month, []).append(bill)
    months = sorted(by_month)
    first_data = history.consumptions[0].start
    out: list[BilledPeriod] = []
    for prev, last in zip(months, months[1:]):
        first = add_months(prev, 1)
        if first < first_data:
            continue
        end = add_months(last, 1)
        bills = by_month[last]
        out.append(
            BilledPeriod(
                first_month=first,
                last_month=last,
                amount=sum(b.amount for b in bills),
                volume=sum(c.volume for c in history.consumptions if first <= c.start < end),
                bills=tuple(b.number for b in bills),
            )
        )
    return out


def average_cost(history: History, months: int = 12) -> BilledPeriod | None:
    """Costo medio al m³ delle ultime bollette, fino a coprire `months` mesi."""
    chosen: list[BilledPeriod] = []
    for period in reversed(billed_periods(history)):
        chosen.append(period)
        if sum(p.months for p in chosen) >= months:
            break
    if not chosen:
        return None
    total = BilledPeriod(
        first_month=chosen[-1].first_month,
        last_month=chosen[0].last_month,
        amount=sum(p.amount for p in chosen),
        volume=sum(p.volume for p in chosen),
        bills=tuple(n for p in reversed(chosen) for n in p.bills),
    )
    return total if total.price is not None else None


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


class _FormParser(HTMLParser):
    """Raccoglie i campi del primo form come li invierebbe il browser."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}
        self.submits: dict[str, str] = {}
        self._depth = 0  # il portale annida un secondo <form> dentro quello principale
        self._done = False
        self._select: str | None = None
        self._select_first: str | None = None
        self._select_chosen = False
        self._textarea: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._done:
            return
        # Con attributi duplicati il browser tiene il primo.
        a: dict[str, str] = {}
        for k, v in attrs:
            a.setdefault(k, v or "")
        if tag == "form":
            self._depth += 1
            return
        if not self._depth:
            return
        name = a.get("name")
        if tag == "input" and name:
            typ = a.get("type", "text").lower()
            if typ in ("submit", "image"):
                self.submits[name] = a.get("value", "")
            elif typ == "button":
                pass
            elif typ in ("radio", "checkbox"):
                if "checked" in a:
                    self.fields[name] = a.get("value", "on")
            else:
                self.fields[name] = a.get("value", "")
        elif tag == "select" and name:
            self._select = name
            self._select_first = None
            self._select_chosen = False
        elif tag == "option" and self._select:
            value = a.get("value", "")
            if self._select_first is None:
                self._select_first = value
            if "selected" in a:
                self.fields[self._select] = value
                self._select_chosen = True
        elif tag == "textarea" and name:
            self._textarea = name
            self.fields[name] = ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self._depth:
            # Come nel browser, i campi dopo il form annidato restano del form principale.
            self._depth -= 1
            if not self._depth:
                self._done = True
        elif tag == "select" and self._select:
            if not self._select_chosen and self._select_first is not None:
                self.fields[self._select] = self._select_first
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data: str) -> None:
        if self._textarea:
            self.fields[self._textarea] += data


def parse_form(page: str) -> tuple[dict[str, str], dict[str, str]]:
    """Ritorna (campi, pulsanti di submit) del form ASP.NET della pagina."""
    parser = _FormParser()
    parser.feed(page)
    return parser.fields, parser.submits


_TAG_RE = re.compile(r"<[^>]+>")


def _block_text(page: str, element_id: str) -> str | None:
    """Testo del <div>/<span> con l'id dato, senza l'etichetta in <strong>."""
    m = re.search(
        r'<(div|span|a)\b[^>]*\bid="' + re.escape(element_id) + r'"[^>]*>(.*?)</\1>',
        page,
        re.S,
    )
    if not m:
        return None
    inner = re.sub(r"<strong\b.*?</strong>", "", m.group(2), flags=re.S)
    text = html_lib.unescape(_TAG_RE.sub("", inner))
    return " ".join(text.split())


def _parse_date(value: str) -> date:
    return datetime.strptime(value.strip(), "%d/%m/%Y").date()


def _parse_number(value: str) -> float:
    # Il portale usa la virgola come separatore decimale e il punto per le migliaia.
    cleaned = re.sub(r"[€\s]", "", value).replace(".", "").replace(",", ".")
    return float(cleaned) if cleaned else 0.0


def _indexes(page: str, marker: str, prefix: str = _PREFIX) -> list[int]:
    return sorted({int(i) for i in re.findall(re.escape(prefix + marker) + r"_(\d+)\"", page)})


_MONTHS = {
    name: i + 1
    for i, name in enumerate(
        "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre".split()
    )
}
_BILL_PREFIX = "MainContent_BillingListUF1_rptGrid_"


def _parse_month(value: str) -> date:
    """'agosto 2026' -> 1/8/2026."""
    parts = value.strip().lower().split()
    if len(parts) != 2 or parts[0] not in _MONTHS:
        raise MySalError(f"Mese non riconosciuto: {value!r}")
    return date(int(parts[1]), _MONTHS[parts[0]], 1)


def _tag_attr(page: str, element_id: str, attr: str) -> str | None:
    """Valore di un attributo del tag con l'id dato."""
    m = re.search(r'<[a-zA-Z]+\b[^>]*\bid="' + re.escape(element_id) + r'"[^>]*>', page)
    if not m:
        return None
    a = re.search(r"\b" + re.escape(attr) + r'="([^"]*)"', m.group(0))
    return html_lib.unescape(a.group(1)) if a else None


def parse_bills(page: str) -> list[Bill]:
    """Estrae le bollette dall'archivio (Bollette.aspx), dalla più vecchia."""
    bills: list[Bill] = []
    for i in _indexes(page, "lnkNBT", _BILL_PREFIX):
        number = _block_text(page, f"{_BILL_PREFIX}lnkNBT_{i}") or ""
        issued = _block_text(page, f"{_BILL_PREFIX}lblDataEmissione_{i}") or ""
        due = _block_text(page, f"{_BILL_PREFIX}lblDataScadenza_{i}")
        last = _block_text(page, f"{_BILL_PREFIX}lblRef_{i}") or ""
        amount = _block_text(page, f"{_BILL_PREFIX}lblFTAP_{i}") or "0"
        paid_title = _tag_attr(page, f"{_BILL_PREFIX}imgPaid_{i}", "title")
        bills.append(
            Bill(
                number=number,
                issued=_parse_date(issued),
                due=_parse_date(due) if due else None,
                last_month=_parse_month(last),
                amount=_parse_number(amount),
                paid=None if paid_title is None else paid_title.strip().lower() == "pagato",
            )
        )
    bills.sort(key=lambda b: (b.last_month, b.issued))
    return bills


def _link(page: str, element_id: str) -> str | None:
    href = _tag_attr(page, element_id, "href")
    if not href:
        return None
    return href if href.startswith("http") else BASE_URL + href.removeprefix("./")


def parse_bills_link(page: str) -> str | None:
    """Link all'archivio bollette dal Cruscotto (contiene un token di sessione)."""
    return _link(page, "MainContent_lnkBollettePay")


def parse_payments(page: str) -> Payments | None:
    """Contatori delle bollette in scadenza e scadute e saldo, dal Cruscotto."""
    expiring = _block_text(page, "MainContent_lblCountInScad")
    expired = _block_text(page, "MainContent_lblCountScad")
    if expiring is None or expired is None:
        return None
    balance = _block_text(page, "MainContent_lblSaldoContabile")
    return Payments(
        expiring_count=int(_parse_number(expiring)),
        expired_count=int(_parse_number(expired)),
        balance=_parse_number(balance) if balance else None,
    )


def parse_history(page: str) -> History:
    """Estrae consumi e letture dall'HTML di StoricoConsumi.aspx."""
    m = re.search(r'id="' + _PREFIX + r'hdCODCVE"[^>]*value="([^"]*)"', page) or re.search(
        r'value="([^"]*)"[^>]*id="' + _PREFIX + r'hdCODCVE"', page
    )
    if not m:
        raise MySalError("Pagina dello storico non riconosciuta (manca il numero contratto)")
    contract = m.group(1).strip()

    consumptions: list[Consumption] = []
    for i in _indexes(page, "rptLV_lblPeriodoRif"):
        period = _block_text(page, f"{_PREFIX}rptLV_lblPeriodoRif_{i}") or ""
        parts = [p.strip() for p in period.split("-")]
        if len(parts) != 2:
            raise MySalError(f"Periodo non riconosciuto: {period!r}")
        volume = _block_text(page, f"{_PREFIX}rptLV_dvCons_{i}") or "0"
        kind = _block_text(page, f"{_PREFIX}rptLV_dvTipo_{i}") or ""
        consumptions.append(
            Consumption(
                start=_parse_date(parts[0]),
                end=_parse_date(parts[1]),
                volume=_parse_number(volume),
                kind=kind,
            )
        )

    readings: list[Reading] = []
    for i in _indexes(page, "rptLECO_lblDTLE"):
        day = _block_text(page, f"{_PREFIX}rptLECO_lblDTLE_{i}") or ""
        meter = _block_text(page, f"{_PREFIX}rptLECO_dvCodmse_{i}") or ""
        value = _block_text(page, f"{_PREFIX}rptLECO_dvLECO_{i}") or "0"
        kind = _block_text(page, f"{_PREFIX}rptLECO_dvFBY_{i}") or ""
        bill = _block_text(page, f"{_PREFIX}rptLECO_dvNFT_{i}") or None
        readings.append(
            Reading(day=_parse_date(day), meter=meter, value=_parse_number(value), kind=kind, bill=bill)
        )

    # Il portale li elenca dal più recente: li vogliamo in ordine cronologico.
    # Per le letture a parità di data (cambio contatore) va prima il contatore
    # rimosso, cioè quello che nella pagina compare dopo.
    consumptions.reverse()
    readings.reverse()
    consumptions.sort(key=lambda c: c.start)
    readings.sort(key=lambda r: r.day)
    return History(contract=contract, consumptions=consumptions, readings=readings)


def _is_login_page(url: str, page: str) -> bool:
    return "login.aspx" in url.lower() or 'name="ctl00$MainContent$txtPassword"' in page


def _login_error(page: str) -> str | None:
    """Messaggio d'errore che il portale mostra dopo un login fallito, se c'è."""
    m = re.search(r'id="MainContent_MessageBoxOut_lblMessage"[^>]*>(.*?)</span>', page, re.S)
    if m:
        text = " ".join(html_lib.unescape(_TAG_RE.sub("", m.group(1))).split())
        return text or None
    return None


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


class MySalClient:
    """Login e lettura dello storico consumi."""

    def __init__(self, session: aiohttp.ClientSession, username: str, password: str) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._home = ""
        # Facoltativo: riceve (metodo, url richiesto, url finale, stato, catena di redirect, pagina).
        self.trace: Callable[[str, str, str, int, list[str], str], None] | None = None

    async def _request(self, method: str, url: str, data: dict[str, str] | None = None) -> tuple[str, str]:
        async with self._session.request(method, url, data=data, headers=_HEADERS, timeout=_TIMEOUT) as resp:
            page = await resp.text()
            if self.trace:
                chain = [f"{h.status} {h.url}" for h in resp.history]
                self.trace(method, url, str(resp.url), resp.status, chain, page)
            resp.raise_for_status()
            return str(resp.url), page

    async def _get(self, url: str) -> tuple[str, str]:
        return await self._request("GET", url)

    async def _post(self, url: str, data: dict[str, str]) -> tuple[str, str]:
        return await self._request("POST", url, data)

    async def login(self) -> None:
        """Apre una sessione nuova sul portale."""
        self._session.cookie_jar.clear()
        try:
            _, page = await self._get(LOGIN_URL)
            fields, submits = parse_form(page)
            if "ctl00$MainContent$txtUserid" not in fields:
                raise MySalError("Pagina di login non riconosciuta")
            fields["__EVENTTARGET"] = ""
            fields["__EVENTARGUMENT"] = ""
            fields["ctl00$MainContent$txtUserid"] = self._username
            fields["ctl00$MainContent$txtPassword"] = self._password
            fields["ctl00$MainContent$btnLogin"] = submits.get("ctl00$MainContent$btnLogin", "Entra")
            url, page = await self._post(LOGIN_URL, fields)
        except _NETWORK_ERRORS as err:
            raise MySalError(f"Portale non raggiungibile: {_describe(err)}") from None
        if _is_login_page(url, page):
            raise MySalAuthError(_login_error(page) or "Credenziali non valide")
        self._home = page  # il Cruscotto, dove sta il link all'archivio bollette

    async def _bills_page(self, link: str) -> list[Bill]:
        url, page = await self._get(link)
        if _is_login_page(url, page):
            raise MySalAuthError("Sessione non accettata dalla pagina bollette")
        return parse_bills(page)

    async def _fetch_billing(self) -> tuple[list[Bill], Payments | None]:
        """Archivio bollette e situazione dei pagamenti.

        Se non si riesce a leggerli, lo storico dei consumi resta valido lo stesso.
        """
        try:
            home = self._home
            if not parse_bills_link(home):
                _, home = await self._get(BASE_URL + "Cruscotto.aspx")
            link = parse_bills_link(home)
            bills = await self._bills_page(link) if link else []
            if not link:
                _LOGGER.warning("Link all'archivio bollette non trovato nel Cruscotto")

            payments = parse_payments(home)
            if payments is None:
                _LOGGER.warning("Contatori delle bollette da pagare non trovati nel Cruscotto")
                return bills, None
            unpaid: dict[str, Bill] = {}
            expired: set[str] = set()
            # Le liste "In scadenza" e "Scaduti" si aprono solo se c'è qualcosa da pagare.
            for count, element_id, is_expired in (
                (payments.expiring_count, "MainContent_lnkExpiring", False),
                (payments.expired_count, "MainContent_lnkExpire", True),
            ):
                list_link = _link(home, element_id) if count else None
                if not list_link:
                    continue
                for bill in await self._bills_page(list_link):
                    unpaid[bill.number] = bill
                    if is_expired:
                        expired.add(bill.number)
            if payments.has_unpaid and not unpaid:
                # Ripiego: le bollette dell'archivio che non risultano pagate.
                unpaid = {b.number: b for b in bills if b.paid is not True}
            return bills, replace(
                payments,
                unpaid=sorted(unpaid.values(), key=lambda b: (b.due or date.max, b.number)),
                expired_numbers=frozenset(expired),
            )
        except MySalAuthError:
            raise
        except MySalError as err:
            _LOGGER.warning("Bollette non leggibili: %s", err)
            return [], None
        except _NETWORK_ERRORS as err:
            _LOGGER.warning("Bollette non leggibili: %s", _describe(err))
            return [], None

    async def fetch_history(self, months: int = 12, bills: bool = True) -> History:
        """Login e lettura dello storico degli ultimi `months` mesi (6, 12, 24 o 36).

        Con `bills` legge anche l'archivio bollette.
        """
        if months not in _RANGE_INDEX:
            raise ValueError("months deve essere 6, 12, 24 o 36")
        await self.login()
        try:
            url, page = await self._get(STORICO_URL)
            if _is_login_page(url, page):
                raise MySalAuthError("Sessione non accettata dal portale")
            fields, _ = parse_form(page)
            if fields.get(_RANGE_FIELD) != str(months):
                fields["__EVENTTARGET"] = f"{_RANGE_FIELD}${_RANGE_INDEX[months]}"
                fields["__EVENTARGUMENT"] = ""
                fields[_RANGE_FIELD] = str(months)
                url, page = await self._post(STORICO_URL, fields)
                if _is_login_page(url, page):
                    raise MySalAuthError("Sessione scaduta durante il cambio periodo")
        except _NETWORK_ERRORS as err:
            raise MySalError(f"Portale non raggiungibile: {_describe(err)}") from None
        history = parse_history(page)
        if bills:
            bill_list, payments = await self._fetch_billing()
            history = replace(history, bills=bill_list, payments=payments)
        return history
