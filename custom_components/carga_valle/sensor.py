"""Sensores: qué hace (o haría) la integración y por qué."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfEnergy, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import plan
from .const import CONF_DIAS_CORRECCION
from .entity import EntidadCarga
from .gestor import EntradaCarga, GestorCarga


@dataclass(frozen=True, kw_only=True)
class DescripcionCarga(SensorEntityDescription):
    valor: Callable[[GestorCarga], Any]
    atributos: Callable[[GestorCarga], dict[str, Any]] | None = None


def _dato(clave: str) -> Callable[[GestorCarga], Any]:
    return lambda g: g.decision.datos.get(clave)


def _importacion(g: GestorCarga, caso: str, periodo: str) -> float | None:
    """kWh previstos en un periodo, sin cargar (`sin_carga`) o cargando."""
    return (g.decision.datos.get(caso) or {}).get(periodo)


def _datos(*claves: str) -> Callable[[GestorCarga], dict[str, Any]]:
    return lambda g: {clave: g.decision.datos[clave] for clave in claves if clave in g.decision.datos}


SENSORES: tuple[DescripcionCarga, ...] = (
    DescripcionCarga(
        key="estado",
        device_class=SensorDeviceClass.ENUM,
        options=list(plan.ESTADOS),
        valor=lambda g: g.decision.estado,
        atributos=lambda g: {
            "motivo": g.decision.motivo,
            "consigna": g.decision.consigna,
            "simulacion": not g.control,
            "encendidos_esta_noche": g.encendidos,
            "cubre": g.decision.datos.get("cubre"),
            "precios": g.decision.datos.get("precios"),
        },
    ),
    # El motivo, como texto, para ponerlo tal cual en un panel.
    DescripcionCarga(key="motivo", valor=lambda g: g.decision.motivo[:255]),
    # El SOC que hace falta al acabar el Valle para no importar en Punta (y en
    # Llano, si los precios lo piden).
    DescripcionCarga(
        key="objetivo",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        valor=_dato("meta"),
        atributos=_datos("necesario", "consigna", "soc_sin_cargar", "soc_posible", "alcanza", "soc_medianoche"),
    ),
    DescripcionCarga(
        key="energia",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        valor=_dato("energia_kwh"),
    ),
    # Lo que se importaría en Punta sin cargar; el resto, en los atributos.
    DescripcionCarga(
        key="importacion_prevista",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        valor=lambda g: _importacion(g, "sin_carga", plan.PUNTA),
        atributos=lambda g: {
            "punta_con_carga": _importacion(g, "con_carga", plan.PUNTA),
            "llano_sin_carga": _importacion(g, "sin_carga", plan.LLANO),
            "llano_con_carga": _importacion(g, "con_carga", plan.LLANO),
            "inevitable": g.decision.datos.get("inevitable_kwh"),
            "sol_previsto": g.decision.datos.get("sol_kwh"),
            "consumo_previsto": g.decision.datos.get("consumo_kwh"),
        },
    ),
    # El SOC real estimado: el del BMS menos lo que marca de más desde la
    # última carga completa (docs/DECISIONES.md §9).
    DescripcionCarga(
        key="soc_estimado",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        valor=lambda g: g.soc_estimado()["estimado"],
        atributos=lambda g: {k: v for k, v in g.soc_estimado().items() if k != "estimado"},
    ),
    DescripcionCarga(
        key="margen_soc",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        valor=lambda g: g.soc_estimado()["margen"],
    ),
    DescripcionCarga(
        key="ultima_carga_completa",
        device_class=SensorDeviceClass.TIMESTAMP,
        valor=lambda g: g.ultima_llena,
    ),
    DescripcionCarga(
        key="dias_sin_carga_completa",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        suggested_display_precision=1,
        valor=lambda g: None if (dias := g.estimacion()[0]) is None else round(dias, 2),
        atributos=lambda g: {"dias_correccion": g.opcion(CONF_DIAS_CORRECCION)},
    ),
    DescripcionCarga(
        key="consumo_casa",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        valor=lambda g: g.consumo_de_dia(),
        atributos=lambda g: g.perfil_atributos(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: EntradaCarga, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(SensorCarga(entry, descripcion) for descripcion in SENSORES)


class SensorCarga(EntidadCarga, SensorEntity):
    entity_description: DescripcionCarga

    def __init__(self, entry: EntradaCarga, descripcion: DescripcionCarga) -> None:
        super().__init__(entry, "sensor", descripcion.key)
        self.entity_description = descripcion

    @property
    def native_value(self) -> Any:
        return self.entity_description.valor(self._gestor)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        atributos = self.entity_description.atributos
        return atributos(self._gestor) if atributos else None
