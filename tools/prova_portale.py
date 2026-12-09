"""Prova il client MySAL dal terminale, senza Home Assistant.

    python tools/prova_portale.py [mesi]

Chiede username e password (la password non viene mostrata né salvata) e
stampa quello che l'integrazione leggerebbe dal portale.
"""

import asyncio
import getpass
import importlib.util
import sys
from pathlib import Path

import aiohttp

_path = Path(__file__).resolve().parents[1] / "custom_components" / "mysal" / "api.py"
DEBUG_DIR = Path(__file__).resolve().parent / "debug"

_spec = importlib.util.spec_from_file_location("mysal_api", _path)
api = importlib.util.module_from_spec(_spec)
sys.modules["mysal_api"] = api
_spec.loader.exec_module(api)


async def main(months: int) -> None:
    username = input("Username MySAL: ").strip()
    password = getpass.getpass("Password MySAL: ")
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar()) as session:
        client = api.MySalClient(session, username, password)
        DEBUG_DIR.mkdir(exist_ok=True)
        for old in DEBUG_DIR.glob("*.html"):
            old.unlink()
        steps = []

        def trace(method, url, final, status, chain, page):
            n = len(steps) + 1
            name = f"{n:02d}_{method}_{final.rsplit('/', 1)[-1].split('?')[0] or 'pagina'}.html"
            (DEBUG_DIR / name).write_text(page, encoding="utf-8")
            line = f"{n:02d} {method} {url} -> {status} {final}" + (f" (redirect: {', '.join(chain)})" if chain else "")
            steps.append(line)
            print(line)

        client.trace = trace
        try:
            history = await client.fetch_history(months)
        except api.MySalAuthError as err:
            print(f"Login rifiutato: {err}")
            return
        except api.MySalError as err:
            print(f"Errore: {err}")
            print(f"Pagine ricevute salvate in {DEBUG_DIR}")
            return
    print(f"\nContratto {history.contract}")
    print(f"\nConsumi ({len(history.consumptions)} periodi):")
    for c in history.consumptions:
        print(f"  {c.start:%d/%m/%Y} - {c.end:%d/%m/%Y}  {c.volume:>7g} m³  {c.kind}")
    print(f"\nLetture ({len(history.readings)}):")
    for r in history.readings:
        print(f"  {r.day:%d/%m/%Y}  {r.meter:<18} {r.value:>8g} m³  {r.kind}")
    real = [c for c in history.consumptions if c.is_real]
    print(f"\nPeriodi reali da importare nelle statistiche: {len(real)}, totale {sum(c.volume for c in real):g} m³")

    print(f"\nBollette ({len(history.bills)}):")
    for b in history.bills:
        paid = {True: "pagata", False: "da pagare", None: "?"}[b.paid]
        print(f"  {b.number}  emessa {b.issued:%d/%m/%Y}  consumi fino a {b.last_month:%m/%Y}  {b.amount:>8.2f} €  {paid}")
    print("\nBollette abbinate ai consumi:")
    for p in api.billed_periods(history):
        price = f"{p.price:.2f} €/m³" if p.price is not None else "-"
        print(f"  {p.first_month:%m/%Y} - {p.last_month:%m/%Y}  {p.amount:>8.2f} €  {p.volume:>5g} m³  {price}  {', '.join(p.bills)}")
    cost = api.average_cost(history, 12)
    if cost:
        print(
            f"\nCosto medio {cost.first_month:%m/%Y} - {cost.last_month:%m/%Y}: "
            f"{cost.amount:.2f} € / {cost.volume:g} m³ = {cost.price:.4f} €/m³"
        )
    else:
        print("\nCosto medio non calcolabile")

    p = history.payments
    if p is None:
        print("\nPagamenti: contatori non trovati nel Cruscotto")
    else:
        from datetime import date

        today = date.today()
        print(
            f"\nPagamenti: stato {p.status(today)}, in scadenza {p.expiring_count}, scadute {p.expired_count}, "
            f"saldo {p.balance} €, da pagare {p.amount_due:.2f} €"
        )
        for b in p.unpaid:
            due = f"{b.due:%d/%m/%Y}" if b.due else "?"
            late = " SCADUTA" if p.is_expired(b, today) else ""
            print(f"  {b.number}  {b.amount:.2f} €  scadenza {due}{late}")


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 36))
