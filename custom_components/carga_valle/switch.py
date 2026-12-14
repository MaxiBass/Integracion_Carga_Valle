"""Interruptores de la integración.

«Control»: encendido, la integración pone el objetivo y enciende la carga
desde la red cuando hace falta; apagado, solo calcula y enseña lo que haría
(simulación).

«Que el sol termine la carga de corrección»: encendido, la carga de
corrección carga desde la red solo lo justo para que el sol la termine de
llenar, si puede; apagado, la llena siempre desde la red (docs/DECISIONES.md
§9).
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_CONTROL, CONF_SOL_TERMINA
from .entity import EntidadCarga
from .gestor import EntradaCarga


async def async_setup_entry(
    hass: HomeAssistant, entry: EntradaCarga, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([Ajuste(entry, CONF_CONTROL), Ajuste(entry, CONF_SOL_TERMINA)])


class Ajuste(EntidadCarga, SwitchEntity):
    """Un ajuste de sí o no, guardado en las opciones."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: EntradaCarga, clave: str) -> None:
        super().__init__(entry, "switch", clave)
        self._clave = clave

    @property
    def is_on(self) -> bool:
        return bool(self._gestor.opcion(self._clave))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._gestor.async_cambiar_ajuste(self._clave, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._gestor.async_cambiar_ajuste(self._clave, False)
