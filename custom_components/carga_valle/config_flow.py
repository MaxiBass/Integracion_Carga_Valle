"""Alta y Configurar: las entidades de las que sale la decisión (también los
precios, opcionales), la batería y la potencia de la red, y lo que hace falta
para vigilar la batería por dentro (opcional): la celda más alta, la
corriente y a quién avisar.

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
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_ANULA_CARGA,
    CONF_AVISO,
    CONF_AVISO_ENTIDADES,
    CONF_CAPACIDAD_BATERIA,
    CONF_CARGA_NEGATIVA,
    CONF_CELDA_MAXIMA,
    CONF_CONSUMO,
    CONF_CORRIENTE,
    CONF_CORRIENTE_MINIMA,
    CONF_ESPERA_ARRANQUE,
    CONF_ESTADO_INVERSOR,
    CONF_INTERRUPTOR_CARGA,
    CONF_MINIMO_VALLE,
    CONF_MINIMOS,
    CONF_OBJETIVO_CARGA,
    CONF_POTENCIA_RED,
    CONF_PRECIOS,
    CONF_PREVISION_HOY,
    CONF_PREVISION_MANANA,
    CONF_SOC,
    CONF_SOC_PROPIO,
    CONF_TARIFA_HOY,
    CONF_TARIFA_MANANA,
    CONF_TENSION_LLENA,
    DOMAIN,
    INSTALACION_POR_DEFECTO,
    PRINCIPALES,
    SUGERIDAS,
    SUGERIDAS_AVISO,
)

_SENSOR = EntitySelector(EntitySelectorConfig(domain="sensor"))
_BINARIO = EntitySelector(EntitySelectorConfig(domain=["binary_sensor", "input_boolean"]))
_NUMERO = EntitySelector(EntitySelectorConfig(domain=["input_number", "number", "sensor"]))


def _caja(minimo: float, maximo: float, paso: float, unidad: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(min=minimo, max=maximo, step=paso, mode=NumberSelectorMode.BOX, unit_of_measurement=unidad)
    )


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
        # La batería por dentro (docs/DECISIONES.md §9).
        vol.Optional(CONF_SOC_PROPIO): _SENSOR,
        vol.Optional(CONF_CELDA_MAXIMA): _SENSOR,
        vol.Optional(CONF_TENSION_LLENA, default=INSTALACION_POR_DEFECTO[CONF_TENSION_LLENA]): _caja(
            2.5, 4.5, 0.01, "V"
        ),
        vol.Optional(CONF_CORRIENTE): _SENSOR,
        vol.Optional(CONF_CARGA_NEGATIVA, default=INSTALACION_POR_DEFECTO[CONF_CARGA_NEGATIVA]): BooleanSelector(),
        vol.Optional(CONF_CORRIENTE_MINIMA, default=INSTALACION_POR_DEFECTO[CONF_CORRIENTE_MINIMA]): _caja(
            0.5, 50, 0.5, "A"
        ),
        vol.Optional(CONF_ESPERA_ARRANQUE, default=INSTALACION_POR_DEFECTO[CONF_ESPERA_ARRANQUE]): _caja(
            1, 60, 1, "min"
        ),
        vol.Optional(CONF_AVISO): EntitySelector(EntitySelectorConfig(domain="notify")),
        vol.Optional(CONF_AVISO_ENTIDADES): EntitySelector(EntitySelectorConfig(multiple=True)),
        vol.Optional(CONF_ANULA_CARGA): EntitySelector(EntitySelectorConfig(domain=["input_boolean", "switch"])),
        vol.Optional(CONF_ESTADO_INVERSOR): EntitySelector(
            EntitySelectorConfig(domain=["sensor", "select", "input_select"])
        ),
    }
)
# Lo que llegó con la vigilancia de la batería (v0.3.0).
_BATERIA = (CONF_CELDA_MAXIMA, CONF_CORRIENTE, CONF_AVISO_ENTIDADES, CONF_ANULA_CARGA)


def _sugeridas(hass: HomeAssistant) -> dict[str, Any]:
    sugeridas: dict[str, Any] = {clave: eid for clave, eid in SUGERIDAS.items() if hass.states.get(eid) is not None}
    if aviso := [eid for eid in SUGERIDAS_AVISO if hass.states.get(eid) is not None]:
        sugeridas[CONF_AVISO_ENTIDADES] = aviso
    return sugeridas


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
        if CONF_TENSION_LLENA not in opciones:
            # Y las de antes de vigilar la batería.
            opciones.update({k: v for k, v in _sugeridas(self.hass).items() if k in _BATERIA})
        if CONF_ESTADO_INVERSOR not in opciones:
            # Y las de antes del estado del inversor (v0.3.4).
            opciones.update({k: v for k, v in _sugeridas(self.hass).items() if k == CONF_ESTADO_INVERSOR})
        if CONF_SOC_PROPIO not in opciones:
            # Y las de antes del SOC propio (v0.5.0).
            opciones.update({k: v for k, v in _sugeridas(self.hass).items() if k == CONF_SOC_PROPIO})
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(ESQUEMA, user_input or opciones),
            errors=errores,
        )
