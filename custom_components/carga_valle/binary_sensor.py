"""Sensores binarios.

- «Orden de cargar»: lo que la integración manda (o mandaría) cargar desde la
  red. En simulación sirve para compararlo, en el historial, con lo que hace
  de verdad la carga de la batería.
- «Carga de corrección»: la carga en marcha es para llenar la batería (con
  «Control» encendido). La automatización de la casa no debe cortarla por SOC,
  sino al llenarse (docs/DECISIONES.md §9).
- «Carga sin arrancar»: la carga desde la red está encendida en Valle y la
  batería no carga, aunque la casa deja potencia libre para ella.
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
    async_add_entities([OrdenCargar(entry), CargaCorreccion(entry), CargaSinArrancar(entry)])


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


class CargaCorreccion(EntidadCarga, BinarySensorEntity):
    def __init__(self, entry: EntradaCarga) -> None:
        super().__init__(entry, "binary_sensor", "carga_correccion")

    @property
    def is_on(self) -> bool:
        decision = self._gestor.decision
        return self._gestor.control and decision.cargar and decision.correccion

    @property
    def extra_state_attributes(self) -> dict:
        decision = self._gestor.decision
        return {
            # Esta noche tocará (o, en simulación, tocaría).
            "prevista": decision.correccion and not (self._gestor.control and decision.cargar),
            "simulacion": not self._gestor.control,
        }


class CargaSinArrancar(EntidadCarga, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, entry: EntradaCarga) -> None:
        super().__init__(entry, "binary_sensor", "carga_sin_arrancar")

    @property
    def is_on(self) -> bool:
        return self._gestor.sin_arrancar

    @property
    def extra_state_attributes(self) -> dict:
        desde = self._gestor.sin_arrancar_desde
        return {
            "desde": None if desde is None else desde.isoformat(),
            # No carga porque la casa se come lo que se puede importar.
            "limitada_por_casa": self._gestor.limitada_por_casa,
            # El estado del inversor si está parado (standby): así no carga.
            "inversor_parado": self._gestor.inversor_parado,
        }
