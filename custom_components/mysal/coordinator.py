"""Aggiornamento periodico dei dati e import delle statistiche."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CURRENCY_EURO, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    BilledPeriod,
    Consumption,
    History,
    MySalAuthError,
    MySalClient,
    MySalError,
    average_cost,
    billed_periods,
)
from .const import (
    CONF_INCLUDE_ESTIMATED,
    COST_MONTHS,
    DEFAULT_INCLUDE_ESTIMATED,
    DOMAIN,
    FIRST_IMPORT_MONTHS,
    REGULAR_MONTHS,
    UPDATE_INTERVAL,
    cost_statistic_id,
    statistic_id,
)
from .statrows import build_rows

_LOGGER = logging.getLogger(__name__)

# Quanto indietro cercare l'ultima riga prima della finestra: i periodi del
# portale durano al più un mese, quindi un anno è abbondante.
LOOKBACK = timedelta(days=366)


@dataclass(frozen=True)
class MySalData:
    """Quello che i sensori leggono."""

    history: History
    cost: BilledPeriod | None  # costo medio delle bollette dell'ultimo anno


class MySalCoordinator(DataUpdateCoordinator[MySalData]):
    """Legge storico e bollette dal portale e li riversa nelle statistiche."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: MySalClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client

    async def _async_update_data(self) -> MySalData:
        contract = self.config_entry.unique_id or ""
        has_stats = await self._has_statistic(statistic_id(contract)) and await self._has_statistic(
            cost_statistic_id(contract)
        )
        months = REGULAR_MONTHS if has_stats else FIRST_IMPORT_MONTHS
        try:
            history = await self.client.fetch_history(months)
        except MySalAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except MySalError as err:
            raise UpdateFailed(str(err)) from err

        if history.contract != contract:
            # Non dovrebbe succedere: il contratto è fissato in configurazione.
            _LOGGER.warning("Il portale mostra il contratto %s invece di %s", history.contract, contract)

        cost = average_cost(history, COST_MONTHS)
        include_estimated = self.config_entry.options.get(CONF_INCLUDE_ESTIMATED, DEFAULT_INCLUDE_ESTIMATED)
        await self._import_statistics(history, cost, include_estimated)
        return MySalData(history=history, cost=cost)

    async def _has_statistic(self, sid: str) -> bool:
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, sid, True, {"sum"}
        )
        return bool(result.get(sid))

    async def _import_statistics(self, history: History, cost: BilledPeriod | None, include_estimated: bool) -> None:
        """Riscrive le statistiche esterne per i periodi letti dal portale.

        Si riscrive tutta la finestra letta (24 o 36 mesi), così un consumo
        stimato viene sostituito da quello reale quando il portale lo
        aggiorna, e i periodi reali non cambiano. Con `include_estimated`
        spento entrano solo i periodi "Reale"; le righe stimate scritte prima
        restano a zero. Ogni periodo è una riga alla mezzanotte del suo primo
        giorno.

        Il costo di un periodo usa il prezzo della bolletta che lo fattura,
        così la somma torna con le bollette; gli altri periodi (non ancora
        fatturati o più vecchi della prima bolletta abbinabile) usano il
        costo medio dell'ultimo anno.
        """
        items = [c for c in history.consumptions if include_estimated or c.is_real]
        if not items:
            return
        contract = history.contract
        volumes = [(_period_start(c), c.volume) for c in items]
        await self._write(
            statistic_id(contract),
            _metadata(statistic_id(contract), f"Consumo acqua SAL {contract}", UnitOfVolume.CUBIC_METERS, "volume"),
            volumes,
            digits=3,
        )

        periods = billed_periods(history)
        prices = [_price_for(c, periods, cost) for c in items]
        if any(p is None for p in prices):
            _LOGGER.debug("Costo non calcolabile: nessuna bolletta abbinabile ai consumi")
            return
        amounts = [(_period_start(c), c.volume * p) for c, p in zip(items, prices)]
        await self._write(
            cost_statistic_id(contract),
            _metadata(cost_statistic_id(contract), f"Costo acqua SAL {contract}", CURRENCY_EURO, None),
            amounts,
            digits=2,
        )

    async def _write(
        self, sid: str, meta: StatisticMetaData, periods: list[tuple[datetime, float]], digits: int
    ) -> None:
        window = min(start for start, _ in periods)
        base, existing = await get_instance(self.hass).async_add_executor_job(
            _read_existing, self.hass, sid, window
        )
        rows = build_rows(periods, existing, base, digits)
        _LOGGER.debug("Scrivo %d righe in %s da %s (somma di partenza %s)", len(rows), sid, window, base)
        async_add_external_statistics(
            self.hass, meta, [StatisticData(start=r.start, state=r.state, sum=r.sum) for r in rows]
        )


def _read_existing(hass: HomeAssistant, sid: str, window: datetime) -> tuple[float, list[datetime]]:
    """Somma dell'ultima riga prima di `window` e inizi delle righe da `window` in poi."""

    def start_of(row: dict) -> datetime:
        start = row["start"]
        return start if isinstance(start, datetime) else dt_util.utc_from_timestamp(start)

    before = statistics_during_period(
        hass, window - LOOKBACK, window, {sid}, "hour", None, {"sum"}
    ).get(sid, [])
    after = statistics_during_period(hass, window, None, {sid}, "hour", None, {"sum"}).get(sid, [])
    base = float(before[-1].get("sum") or 0.0) if before else 0.0
    return base, [start_of(r) for r in after]


def _price_for(item: Consumption, periods: list[BilledPeriod], cost: BilledPeriod | None) -> float | None:
    for period in periods:
        if period.covers(item.start) and period.price is not None:
            return period.price
    return cost.price if cost else None


def _period_start(item: Consumption) -> datetime:
    return dt_util.as_utc(datetime.combine(item.start, time.min, tzinfo=dt_util.get_default_time_zone()))


def _metadata(sid: str, name: str, unit: str, unit_class: str | None) -> StatisticMetaData:
    meta: dict = {
        "has_sum": True,
        "name": name,
        "source": DOMAIN,
        "statistic_id": sid,
        "unit_of_measurement": unit,
    }
    # I campi di StatisticMetaData sono cambiati fra le versioni di Home Assistant.
    fields = getattr(StatisticMetaData, "__annotations__", {})
    if "mean_type" in fields:
        from homeassistant.components.recorder.models import StatisticMeanType

        meta["mean_type"] = StatisticMeanType.NONE
    if "has_mean" in fields:
        meta["has_mean"] = False
    if "unit_class" in fields:
        meta["unit_class"] = unit_class
    return meta  # type: ignore[return-value]
