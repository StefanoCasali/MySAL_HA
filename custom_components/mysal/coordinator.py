"""Aggiornamento periodico dei dati e import delle statistiche."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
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
    COST_MONTHS,
    DOMAIN,
    FIRST_IMPORT_MONTHS,
    REGULAR_MONTHS,
    UPDATE_INTERVAL,
    cost_statistic_id,
    statistic_id,
)

_LOGGER = logging.getLogger(__name__)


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
        last_volume = await self._last_statistic(statistic_id(contract))
        last_cost = await self._last_statistic(cost_statistic_id(contract))
        months = REGULAR_MONTHS if last_volume and last_cost else FIRST_IMPORT_MONTHS
        try:
            history = await self.client.fetch_history(months)
        except MySalAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except MySalError as err:
            raise UpdateFailed(str(err)) from err

        if history.contract != contract:
            # Non dovrebbe succedere: il contratto è fissato in configurazione.
            _LOGGER.warning("Il portale mostra il contratto %s invece di %s", history.contract, contract)
            last_volume = await self._last_statistic(statistic_id(history.contract))
            last_cost = await self._last_statistic(cost_statistic_id(history.contract))

        cost = average_cost(history, COST_MONTHS)
        self._import_statistics(history, cost, last_volume, last_cost)
        return MySalData(history=history, cost=cost)

    async def _last_statistic(self, sid: str) -> tuple[float, float] | None:
        """(inizio come timestamp, somma) dell'ultima riga già importata."""
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, sid, True, {"sum"}
        )
        rows = result.get(sid)
        if not rows:
            return None
        start = rows[0]["start"]
        if isinstance(start, datetime):
            start = start.timestamp()
        return float(start), float(rows[0].get("sum") or 0.0)

    def _import_statistics(
        self,
        history: History,
        cost: BilledPeriod | None,
        last_volume: tuple[float, float] | None,
        last_cost: tuple[float, float] | None,
    ) -> None:
        """Aggiunge alle statistiche esterne i periodi reali non ancora importati.

        Si importano solo i consumi "Reale": quelli stimati vengono poi
        ricalcolati dal portale e cambierebbero valore e date. Ogni periodo
        diventa una riga alla mezzanotte del suo primo giorno.

        Il costo di un periodo usa il prezzo della bolletta che lo fattura,
        così la somma torna con le bollette; i periodi non ancora fatturati
        (o più vecchi della prima bolletta abbinabile) usano il costo medio
        dell'ultimo anno.
        """
        periods = billed_periods(history)
        volume_start, volume_sum = last_volume or (float("-inf"), 0.0)
        cost_start, cost_sum = last_cost or (float("-inf"), 0.0)
        volume_rows: list[StatisticData] = []
        cost_rows: list[StatisticData] = []
        cost_stopped = False

        for item in history.consumptions:
            if not item.is_real:
                continue
            start = _period_start(item)
            ts = start.timestamp()
            if ts > volume_start:
                volume_sum += item.volume
                volume_rows.append(StatisticData(start=start, sum=volume_sum, state=item.volume))
            if ts > cost_start and not cost_stopped:
                price = _price_for(item, periods, cost)
                if price is None:
                    # Senza un prezzo ci si ferma qui, per non lasciare buchi nella somma.
                    cost_stopped = True
                    continue
                amount = round(item.volume * price, 2)
                cost_sum = round(cost_sum + amount, 2)
                cost_rows.append(StatisticData(start=start, sum=cost_sum, state=amount))

        contract = history.contract
        if volume_rows:
            _LOGGER.debug("Importo %d periodi di consumo", len(volume_rows))
            meta = _metadata(
                statistic_id(contract), f"Consumo acqua SAL {contract}", UnitOfVolume.CUBIC_METERS, "volume"
            )
            async_add_external_statistics(self.hass, meta, volume_rows)
        if cost_rows:
            _LOGGER.debug("Importo %d periodi di costo", len(cost_rows))
            meta = _metadata(cost_statistic_id(contract), f"Costo acqua SAL {contract}", CURRENCY_EURO, None)
            async_add_external_statistics(self.hass, meta, cost_rows)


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
