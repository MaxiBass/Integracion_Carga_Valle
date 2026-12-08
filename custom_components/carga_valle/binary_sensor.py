"""«Orden de cargar»: lo que la integración manda (o mandaría) cargar desde
la red.

En simulación sirve para compararlo, en el historial, con lo que hace de
verdad la carga de la batería.
"""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import EntidadCarga
from .gestor import EntradaCarga


async def async_setup_entry(
    hass: HomeAssistant, entry: EntradaCarga, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([OrdenCargar(entry)])


class OrdenCargar(EntidadCarga, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING

    def __init__(self, entry: EntradaCarga) -> None:
        super().__init__(entry, "binary_sensor", "orden")

    @property
    def is_on(self) -> bool:
        return self._gestor.decision.cargar

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "estado": self._gestor.decision.estado,
            "consigna": self._gestor.decision.consigna,
            "simulacion": not self._gestor.control,
        }
