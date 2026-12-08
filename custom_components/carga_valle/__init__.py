"""Carga Valle: decide, en la madrugada de los días con tarifa por periodos,
hasta qué SOC cargar la batería desde la red en Valle para que ese día no se
importe en Punta. Ver README y docs/DECISIONES.md.
"""
from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .gestor import EntradaCarga, GestorCarga

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SWITCH, Platform.NUMBER]


async def async_setup_entry(hass: HomeAssistant, entry: EntradaCarga) -> bool:
    gestor = GestorCarga(hass, entry)
    await gestor.async_cargar()
    entry.runtime_data = gestor
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    gestor.async_arrancar()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EntradaCarga) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_parar()
    return unload_ok
