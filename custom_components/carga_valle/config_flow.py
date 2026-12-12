"""Alta y Configurar: las entidades de las que sale la decisión (también los
precios, opcionales), la batería y la potencia de la red.

Los ajustes del día a día (margen de la previsión solar y prudencia con el
consumo) no están aquí: son entidades del dispositivo y se cambian desde un
panel sin recargar.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_CAPACIDAD_BATERIA,
    CONF_CONSUMO,
    CONF_INTERRUPTOR_CARGA,
    CONF_MINIMO_VALLE,
    CONF_MINIMOS,
    CONF_OBJETIVO_CARGA,
    CONF_POTENCIA_RED,
    CONF_PRECIOS,
    CONF_PREVISION_HOY,
    CONF_PREVISION_MANANA,
    CONF_SOC,
    CONF_TARIFA_HOY,
    CONF_TARIFA_MANANA,
    DOMAIN,
    PRINCIPALES,
    SUGERIDAS,
)

_SENSOR = EntitySelector(EntitySelectorConfig(domain="sensor"))
_BINARIO = EntitySelector(EntitySelectorConfig(domain=["binary_sensor", "input_boolean"]))
_NUMERO = EntitySelector(EntitySelectorConfig(domain=["input_number", "number", "sensor"]))

ESQUEMA = vol.Schema(
    {
        vol.Required(CONF_SOC): _SENSOR,
        vol.Required(CONF_CAPACIDAD_BATERIA): NumberSelector(
            NumberSelectorConfig(min=1, max=200, step=0.1, mode=NumberSelectorMode.BOX, unit_of_measurement="kWh")
        ),
        vol.Required(CONF_POTENCIA_RED): NumberSelector(
            NumberSelectorConfig(min=0.5, max=50, step=0.05, mode=NumberSelectorMode.BOX, unit_of_measurement="kW")
        ),
        vol.Required(CONF_CONSUMO): _SENSOR,
        vol.Required(CONF_TARIFA_HOY): _BINARIO,
        vol.Optional(CONF_TARIFA_MANANA): _BINARIO,
        vol.Required(CONF_PREVISION_HOY): _SENSOR,
        vol.Optional(CONF_PREVISION_MANANA): _SENSOR,
        vol.Required(CONF_OBJETIVO_CARGA): EntitySelector(EntitySelectorConfig(domain=["input_number", "number"])),
        vol.Required(CONF_INTERRUPTOR_CARGA): EntitySelector(
            EntitySelectorConfig(domain=["input_boolean", "switch"])
        ),
        **{vol.Optional(clave): _NUMERO for clave in CONF_MINIMOS},
        vol.Optional(CONF_MINIMO_VALLE): _NUMERO,
        **{vol.Optional(clave): _NUMERO for clave in CONF_PRECIOS},
    }
)


def _sugeridas(hass: HomeAssistant) -> dict[str, Any]:
    return {clave: eid for clave, eid in SUGERIDAS.items() if hass.states.get(eid) is not None}


def _validar(datos: dict[str, Any]) -> dict[str, str]:
    usadas = [datos[clave] for clave in PRINCIPALES if datos.get(clave)]
    if len(usadas) != len(set(usadas)):
        return {"base": "misma_entidad"}
    return {}


class CargaValleConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OpcionesCargaValle:
        return OpcionesCargaValle()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errores: dict[str, str] = {}
        if user_input is not None:
            errores = _validar(user_input)
            if not errores:
                return self.async_create_entry(title="Carga Valle", data={}, options=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(ESQUEMA, user_input or _sugeridas(self.hass)),
            errors=errores,
        )


class OpcionesCargaValle(OptionsFlowWithReload):
    """Configurar: cambiar las entidades. Los ajustes y lo aprendido siguen."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errores: dict[str, str] = {}
        if user_input is not None:
            errores = _validar(user_input)
            if not errores:
                # Un campo opcional vaciado desaparece; los ajustes (que no
                # salen en el formulario) se conservan.
                ajustes = {k: v for k, v in self.config_entry.options.items() if k not in ESQUEMA.schema}
                return self.async_create_entry(data={**ajustes, **user_input})
        opciones = dict(self.config_entry.options)
        if not any(clave in opciones for clave in CONF_PRECIOS):
            # Entradas de antes de los precios: salen sugeridos, como en el alta.
            opciones.update({k: v for k, v in _sugeridas(self.hass).items() if k in CONF_PRECIOS})
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(ESQUEMA, user_input or opciones),
            errors=errores,
        )
