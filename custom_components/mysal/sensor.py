"""Sensori MySAL."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import CURRENCY_EURO, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import MySalConfigEntry
from .const import DOMAIN, MANUFACTURER
from .coordinator import MySalCoordinator, MySalData


def _period(start: date, end: date) -> str:
    return f"{start:%d/%m/%Y} - {end:%d/%m/%Y}"


@dataclass(frozen=True, kw_only=True)
class MySalSensorDescription(SensorEntityDescription):
    value_fn: Callable[[MySalData], Any]
    attrs_fn: Callable[[MySalData], dict[str, Any]] = lambda _: {}


def _reading_attrs(d: MySalData) -> dict[str, Any]:
    r = d.history.last_reading
    if r is None:
        return {}
    return {"data_lettura": r.day.isoformat(), "misuratore": r.meter, "tipo_lettura": r.kind, "bolletta": r.bill}


def _real_attrs(d: MySalData) -> dict[str, Any]:
    c = d.history.last_real_consumption
    return {"periodo": _period(c.start, c.end)} if c else {}


def _current_attrs(d: MySalData) -> dict[str, Any]:
    c = d.history.current_consumption
    return {"periodo": _period(c.start, c.end), "tipo_consumo": c.kind} if c else {}


def _cost_attrs(d: MySalData) -> dict[str, Any]:
    c = d.cost
    if c is None:
        return {}
    return {
        "mesi_fatturati": f"{c.first_month:%m/%Y} - {c.last_month:%m/%Y}",
        "importo_bollette": round(c.amount, 2),
        "consumo_m3": c.volume,
        "bollette": list(c.bills),
    }


def _bill_attrs(d: MySalData) -> dict[str, Any]:
    b = d.history.last_bill
    if b is None:
        return {}
    return {
        "numero": b.number,
        "data_emissione": b.issued.isoformat(),
        "data_scadenza": b.due.isoformat() if b.due else None,
        "consumi_fino_a": f"{b.last_month:%m/%Y}",
        "pagata": b.paid,
    }


def _today() -> date:
    return dt_util.now().date()


def _status(d: MySalData) -> str | None:
    p = d.history.payments
    return p.status(_today()) if p else None


def _payments_attrs(d: MySalData) -> dict[str, Any]:
    p = d.history.payments
    if p is None:
        return {}
    today = _today()
    return {
        "in_scadenza": p.expiring_count,
        "scadute": p.expired_count,
        "bollette_da_pagare": [
            {
                "numero": b.number,
                "importo": b.amount,
                "scadenza": b.due.isoformat() if b.due else None,
                "consumi_fino_a": f"{b.last_month:%m/%Y}",
                "scaduta": p.is_expired(b, today),
            }
            for b in p.unpaid
        ],
    }


def _next_due_attrs(d: MySalData) -> dict[str, Any]:
    p = d.history.payments
    b = p.next_due if p else None
    return {"numero": b.number, "importo": b.amount} if b else {}


SENSORS: tuple[MySalSensorDescription, ...] = (
    MySalSensorDescription(
        key="lettura_contatore",
        translation_key="lettura_contatore",
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        value_fn=lambda d: d.history.last_reading.value if d.history.last_reading else None,
        attrs_fn=_reading_attrs,
    ),
    MySalSensorDescription(
        key="data_ultima_lettura",
        translation_key="data_ultima_lettura",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda d: d.history.last_reading.day if d.history.last_reading else None,
    ),
    MySalSensorDescription(
        key="consumo_ultimo_periodo_reale",
        translation_key="consumo_ultimo_periodo_reale",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        value_fn=lambda d: d.history.last_real_consumption.volume if d.history.last_real_consumption else None,
        attrs_fn=_real_attrs,
    ),
    MySalSensorDescription(
        key="consumo_periodo_corrente",
        translation_key="consumo_periodo_corrente",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        value_fn=lambda d: d.history.current_consumption.volume if d.history.current_consumption else None,
        attrs_fn=_current_attrs,
    ),
    MySalSensorDescription(
        key="costo_medio_acqua",
        translation_key="costo_medio_acqua",
        native_unit_of_measurement=f"{CURRENCY_EURO}/{UnitOfVolume.CUBIC_METERS}",
        suggested_display_precision=2,
        value_fn=lambda d: round(d.cost.price, 4) if d.cost and d.cost.price is not None else None,
        attrs_fn=_cost_attrs,
    ),
    MySalSensorDescription(
        key="importo_ultima_bolletta",
        translation_key="importo_ultima_bolletta",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY_EURO,
        suggested_display_precision=2,
        value_fn=lambda d: d.history.last_bill.amount if d.history.last_bill else None,
        attrs_fn=_bill_attrs,
    ),
    MySalSensorDescription(
        key="stato_bollette",
        translation_key="stato_bollette",
        device_class=SensorDeviceClass.ENUM,
        options=["pagate", "da_pagare", "scaduta"],
        value_fn=_status,
        attrs_fn=_payments_attrs,
    ),
    MySalSensorDescription(
        key="importo_da_pagare",
        translation_key="importo_da_pagare",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY_EURO,
        suggested_display_precision=2,
        value_fn=lambda d: d.history.payments.amount_due if d.history.payments else None,
    ),
    MySalSensorDescription(
        key="scadenza_pagamento",
        translation_key="scadenza_pagamento",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda d: (
            d.history.payments.next_due.due if d.history.payments and d.history.payments.next_due else None
        ),
        attrs_fn=_next_due_attrs,
    ),
    MySalSensorDescription(
        key="saldo_contabile",
        translation_key="saldo_contabile",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY_EURO,
        suggested_display_precision=2,
        value_fn=lambda d: d.history.payments.balance if d.history.payments else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: MySalConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(MySalSensor(coordinator, d) for d in SENSORS)


class MySalSensor(CoordinatorEntity[MySalCoordinator], SensorEntity):
    _attr_has_entity_name = True
    entity_description: MySalSensorDescription

    def __init__(self, coordinator: MySalCoordinator, description: MySalSensorDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        contract = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{contract}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, contract)},
            name=f"Contratto acqua {contract}",
            manufacturer=MANUFACTURER,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://utenti.sal.lo.it/RetiVendita/Pages/StoricoConsumi.aspx",
        )

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.entity_description.attrs_fn(self.coordinator.data)
