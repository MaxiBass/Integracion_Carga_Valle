"""El estado vivo: lee las entradas, decide, manda y aprende.

Cada minuto (y cuando cambian el interruptor de la carga, su objetivo o los
sensores de tarifa) hace una foto de las entradas, llama a `plan.decidir` y,
si «Control» está encendido y toca cargar, escribe la consigna en el ayudante
del objetivo y enciende el interruptor de la carga desde la red. **Nunca
apaga nada**: parar la carga (al llegar, con sol o al acabar el Valle) es
cosa de lo que la casa tenga detrás de ese interruptor. Con «Control»
apagado no toca nada: solo enseña lo que haría (simulación).

De paso aprende el consumo de la casa hora a hora (docs/DECISIONES.md §6) de
las estadísticas horarias del recorder: al darse de alta, las últimas cuatro
semanas; después, cada madrugada, el día anterior.

Y vigila la batería por dentro (docs/DECISIONES.md §9): apunta cuándo se
llena de verdad (la celda más alta en su umbral), de ahí saca cuánto marca de
más el SOC del BMS, y avisa si la carga desde la red está encendida en Valle
pero la batería no carga.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
import json
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STOP,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import plan
from .const import (
    CONSUMO_MEDIA,
    LIBRE_MINIMO,
    AJUSTES_POR_DEFECTO,
    APRENDER_DESDE,
    CAMBIO_MEDIDA,
    CONF_ANULA_CARGA,
    CONF_AVISO,
    CONF_AVISO_ENTIDADES,
    CONF_CAPACIDAD_BATERIA,
    CONF_CARGA_NEGATIVA,
    CONF_CELDA_MAXIMA,
    CONF_CONSUMO,
    CONF_CONTROL,
    CONF_CORRIENTE,
    CONF_CORRIENTE_MINIMA,
    CONF_DERIVA,
    CONF_DIAS_CORRECCION,
    CONF_SOL_TERMINA,
    CONF_ESPERA_ARRANQUE,
    CONF_ESTADO_INVERSOR,
    CONF_INTERRUPTOR_CARGA,
    CONF_MARGEN_PREVISION,
    CONF_MINIMO_VALLE,
    CONF_MINIMOS,
    CONF_OBJETIVO_CARGA,
    CONF_POTENCIA_RED,
    CONF_PRECIO_EXCEDENTES,
    CONF_PRECIO_LLANO,
    CONF_PRECIO_PUNTA,
    CONF_PRECIO_VALLE,
    CONF_PREVISION_HOY,
    CONF_PREVISION_MANANA,
    CONF_PRUDENCIA,
    CONF_SOC,
    CONF_SOC_PROPIO,
    CONF_TARIFA_HOY,
    CONF_TARIFA_MANANA,
    CONF_TENSION_LLENA,
    CONFIRMA_FLOTACION,
    CONFIRMA_LLENA,
    SOC_FLOTACION,
    SOC_VACIA,
    TENSION_FLOTACION,
    DESVIO_IMPOSIBLE,
    DIAS_BUSCA_LLENA,
    DIAS_SEMILLA,
    DIAS_TARIFA_GUARDADOS,
    DOMAIN,
    ESPERA_ULTIMA_HORA,
    ESTADOS_PARADO,
    FIN_VALLE,
    FUENTES,
    HORA_DECISION,
    HORAS_MINIMAS,
    INSTALACION_POR_DEFECTO,
    INTERVALO,
    MARGEN_DERIVA,
    MARGEN_MEDIDA,
    MARGEN_ORDEN,
    MAX_ENCENDIDOS,
    MINIMO_VALLE_POR_DEFECTO,
    MINIMOS_POR_DEFECTO,
    REINTENTO,
    REINTENTO_APRENDER,
    REPASO_MEDIDA,
    RETRASO_GUARDADO,
    VERSION_ALMACEN,
)

_LOGGER = logging.getLogger(__name__)

type EntradaCarga = ConfigEntry[GestorCarga]

# Los dos perfiles de consumo: días con periodos y días de Valle entero.
LABORABLE = "laborable"
VALLE_ENTERO = "valle"


def _ahora() -> datetime:
    """Hora actual (UTC). Aparte para que las pruebas puedan mover el reloj."""
    return dt_util.utcnow()


def senal_actualizado(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_actualizado"


async def leer_consumo(
    hass: HomeAssistant, entity_id: str, inicio: datetime, fin: datetime
) -> dict[datetime, float] | None:
    """kWh de cada hora entre `inicio` y `fin`, por su inicio (UTC), de las
    estadísticas horarias del recorder: la potencia media de una hora, en kW,
    es su energía en kWh. None si no hay recorder.

    Aparte para que las pruebas puedan dar los datos.
    """
    if "recorder" not in hass.config.components:
        return None
    from homeassistant.components.recorder.statistics import statistics_during_period
    from homeassistant.helpers.recorder import get_instance

    filas = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, inicio, fin, {entity_id}, "hour", {"power": "kW"}, {"mean"}
    )
    horas: dict[datetime, float] = {}
    for fila in filas.get(entity_id, []):
        media = fila.get("mean")
        if media is None:
            continue
        empieza = fila["start"]
        if not isinstance(empieza, datetime):
            empieza = dt_util.utc_from_timestamp(float(empieza))
        horas[empieza] = max(float(media), 0.0)
    return horas


async def leer_maximos(
    hass: HomeAssistant, entity_id: str, inicio: datetime, fin: datetime
) -> dict[datetime, float] | None:
    """El máximo de cada hora entre `inicio` y `fin`, por su inicio (UTC), de
    las estadísticas horarias del recorder. None si no hay recorder.

    Aparte para que las pruebas puedan dar los datos.
    """
    return await _leer_extremos(hass, entity_id, inicio, fin, "max")


async def leer_minimos(
    hass: HomeAssistant, entity_id: str, inicio: datetime, fin: datetime
) -> dict[datetime, float] | None:
    """Como `leer_maximos`, con el mínimo de cada hora."""
    return await _leer_extremos(hass, entity_id, inicio, fin, "min")


async def _leer_extremos(
    hass: HomeAssistant, entity_id: str, inicio: datetime, fin: datetime, tipo: str
) -> dict[datetime, float] | None:
    if "recorder" not in hass.config.components:
        return None
    from homeassistant.components.recorder.statistics import statistics_during_period
    from homeassistant.helpers.recorder import get_instance

    filas = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, inicio, fin, {entity_id}, "hour", None, {tipo}
    )
    horas: dict[datetime, float] = {}
    for fila in filas.get(entity_id, []):
        valor = fila.get(tipo)
        if valor is None:
            continue
        empieza = fila["start"]
        if not isinstance(empieza, datetime):
            empieza = dt_util.utc_from_timestamp(float(empieza))
        horas[empieza] = float(valor)
    return horas


def sol_por_horas(atributos: Mapping[str, Any], dia: date) -> list[float] | None:
    """kWh de sol previstos en cada hora (local) de `dia`, de los atributos de
    un sensor de Solcast: `detailedHourly` (kWh en cada hora) o, si no está,
    `detailedForecast` (kW medios en cada media hora). None si no trae ese día.
    """
    for clave, horas_por_tramo in (("detailedHourly", 1.0), ("detailedForecast", 0.5)):
        tramos = atributos.get(clave)
        if not isinstance(tramos, list):
            continue
        sol, hay = [0.0] * 24, False
        for tramo in tramos:
            try:
                inicio = tramo["period_start"]
                if not isinstance(inicio, datetime):
                    inicio = datetime.fromisoformat(str(inicio))
                inicio = dt_util.as_local(inicio)
                kwh = float(tramo["pv_estimate"]) * horas_por_tramo
            except (KeyError, TypeError, ValueError):
                continue
            if inicio.date() == dia:
                sol[inicio.hour] += max(kwh, 0.0)
                hay = True
        if hay:
            return sol
    return None


def _fecha(texto: Any) -> bool:
    try:
        date.fromisoformat(str(texto))
    except ValueError:
        return False
    return isinstance(texto, str)


def _porcentaje(valor: Any) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and 0 <= valor <= 100


class GestorCarga:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.opciones = {**AJUSTES_POR_DEFECTO, **entry.options}
        self.almacen: Store[dict[str, Any]] = Store(hass, VERSION_ALMACEN, DOMAIN)
        self.memoria = plan.Memoria()
        self.decision = plan.Decision(plan.SIN_DATOS, False, "Arrancando.")
        # Aprendido.
        self.perfiles = {LABORABLE: plan.Perfil(), VALLE_ENTERO: plan.Perfil()}
        self.aprendido_hasta: str | None = None  # último día aprendido (ISO)
        # Lo que dijo el sensor de tarifa de cada día visto: para clasificar
        # los días al aprenderlos (los que no se vieron, por el calendario).
        self.dias_tarifa: dict[str, bool] = {}
        # Últimos SOC mínimos conocidos: si sus entidades dejan de estar
        # disponibles, se sigue con ellos.
        self.minimos = list(MINIMOS_POR_DEFECTO)
        self.minimo_valle = MINIMO_VALLE_POR_DEFECTO
        # Encendidos mandados esta noche (no se guardan).
        self.encendidos = 0
        self._noche_encendidos: str | None = None
        self._aviso_tope = False
        self._orden_en: datetime | None = None
        self._encendido_en: datetime | None = None
        self._aprendiendo = False
        self._aprender_en: datetime | None = None
        self._aviso_aprender = False
        self._aviso_sin_datos = False
        # La batería por dentro: cuándo se llenó por última vez (UTC) y desde
        # cuándo está la celda más alta en su umbral.
        self.ultima_llena: datetime | None = None
        self._llena_desde: datetime | None = None
        self._flota_desde: datetime | None = None
        self._buscada_llena = False
        # Y cuándo se vació (el BMS a 0 %: también corrige ahí su SOC, y la
        # deriva vuelve a contar desde ese momento).
        self.ultima_vacia: datetime | None = None
        self._vacia_desde: datetime | None = None
        self._buscada_vacia = False
        # La última deriva medida contra el SOC propio (puntos, y cuándo): si
        # ese SOC falta, se sigue contando por días desde ella.
        self.medida: tuple[float, datetime] | None = None
        # Vigilancia de la carga: cuándo se vio encendida, cuándo empezó a
        # tocar que cargue, la última vez que se vio cargar y el aviso.
        self._encendida_en: datetime | None = None
        self._debe_desde: datetime | None = None
        self._carga_vista: datetime | None = None
        self.sin_arrancar = False
        self.sin_arrancar_desde: datetime | None = None
        self._avisado_en: datetime | None = None
        self._aviso_anula = False
        # El inversor parado (standby): su estado si lo está, y el último
        # aviso por ello (aparte del otro: es otra causa).
        self.inversor_parado: str | None = None
        self._avisado_parado_en: datetime | None = None
        self._aviso_parado = False
        # La carga no avanza porque la casa se come lo que se puede importar
        # (no es que no arranque), y el consumo de los últimos minutos (kW).
        self.limitada_por_casa = False
        self._consumos: deque[tuple[datetime, float]] = deque()
        # Lo último que se mandó guardar (en JSON), para pedirlo solo si cambia.
        self._foto_guardada: str | None = None
        self._quitar: list[Callable[[], None]] = []
        self._quitar_parada: Callable[[], None] | None = None

    # ── Arranque y parada ──────────────────────────────────────────────

    async def async_cargar(self) -> None:
        datos = await self.almacen.async_load() or {}
        self.memoria = plan.Memoria.desde_dict(datos.get("memoria"))
        perfiles = datos.get("perfiles")
        if isinstance(perfiles, dict):
            for tipo in self.perfiles:
                self.perfiles[tipo] = plan.Perfil.desde_dict(perfiles.get(tipo))
        if _fecha(datos.get("aprendido_hasta")):
            self.aprendido_hasta = datos["aprendido_hasta"]
        dias = datos.get("dias_tarifa")
        if isinstance(dias, dict):
            self.dias_tarifa = {d: v for d, v in dias.items() if _fecha(d) and isinstance(v, bool)}
        minimos = datos.get("minimos")
        if isinstance(minimos, list) and len(minimos) == len(CONF_MINIMOS) and all(map(_porcentaje, minimos)):
            self.minimos = [float(v) for v in minimos]
        if _porcentaje(datos.get("minimo_valle")):
            self.minimo_valle = float(datos["minimo_valle"])
        try:
            llena = datetime.fromisoformat(str(datos.get("ultima_llena")))
        except ValueError:
            llena = None
        if llena is not None and llena.tzinfo is not None:
            self.ultima_llena = dt_util.as_utc(llena)
        try:
            vacia = datetime.fromisoformat(str(datos.get("ultima_vacia")))
        except ValueError:
            vacia = None
        if vacia is not None and vacia.tzinfo is not None:
            self.ultima_vacia = dt_util.as_utc(vacia)
        try:
            puntos, cuando = datos["medida"]
            puntos, cuando = float(puntos), datetime.fromisoformat(cuando)
        except (KeyError, TypeError, ValueError):
            pass
        else:
            if 0 <= puntos <= 100 and cuando.tzinfo is not None:
                self.medida = (puntos, dt_util.as_utc(cuando))

    @callback
    def async_arrancar(self) -> None:
        vigiladas = [
            eid
            for clave in (CONF_INTERRUPTOR_CARGA, CONF_OBJETIVO_CARGA, CONF_TARIFA_HOY, CONF_TARIFA_MANANA)
            if (eid := self.opciones.get(clave))
        ]
        self._quitar = [
            async_track_state_change_event(self.hass, vigiladas, self._al_cambiar),
            async_track_time_interval(self.hass, self._al_tocar, INTERVALO, name=f"{DOMAIN} decisión"),
        ]
        # La celda y la corriente cambian cada pocos segundos: sin decidir.
        if bateria := [eid for clave in (CONF_CELDA_MAXIMA, CONF_CORRIENTE) if (eid := self.opciones.get(clave))]:
            self._quitar.append(async_track_state_change_event(self.hass, bateria, self._al_cambiar_bateria))
        self._quitar_parada = self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._al_parar)
        self.async_actualizar()

    async def async_parar(self) -> None:
        for quitar in self._quitar:
            quitar()
        self._quitar = []
        if self._quitar_parada is not None:
            self._quitar_parada()
            self._quitar_parada = None
        await self.almacen.async_save(self._datos())

    @callback
    def _al_parar(self, _event: Event) -> None:
        self._quitar_parada = None
        self.almacen.async_delay_save(self._datos, 0)

    def _guardar(self) -> None:
        """Pide guardar en disco, con retraso, si algo ha cambiado.

        Pedirlo en cada vuelta no serviría: el almacén aplaza la escritura
        mientras le sigan llegando peticiones, y no escribiría hasta parar.
        """
        foto = json.dumps(self._datos(), sort_keys=True, default=str)
        if foto != self._foto_guardada:
            self._foto_guardada = foto
            self.almacen.async_delay_save(self._datos, RETRASO_GUARDADO)

    def _datos(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry.entry_id,
            "memoria": self.memoria.a_dict(),
            "perfiles": {tipo: perfil.a_dict() for tipo, perfil in self.perfiles.items()},
            "aprendido_hasta": self.aprendido_hasta,
            "dias_tarifa": dict(self.dias_tarifa),
            "minimos": list(self.minimos),
            "minimo_valle": self.minimo_valle,
            "ultima_llena": None if self.ultima_llena is None else self.ultima_llena.isoformat(),
            "ultima_vacia": None if self.ultima_vacia is None else self.ultima_vacia.isoformat(),
            "medida": None if self.medida is None else [round(self.medida[0], 1), self.medida[1].isoformat()],
        }

    # ── Ajustes ────────────────────────────────────────────────────────

    def opcion(self, clave: str) -> Any:
        return self.opciones.get(clave, AJUSTES_POR_DEFECTO.get(clave))

    @property
    def control(self) -> bool:
        return bool(self.opcion(CONF_CONTROL))

    async def async_cambiar_ajuste(self, clave: str, valor: Any) -> None:
        """Cambia un ajuste (desde su entidad) sin recargar.

        Apagar «Control» no para una carga en marcha: la para lo de siempre
        (al llegar al objetivo o al acabar el Valle).
        """
        self.opciones[clave] = valor
        self.hass.config_entries.async_update_entry(self.entry, options={**self.entry.options, clave: valor})
        self.async_actualizar()

    def limites_objetivo(self) -> tuple[float, float]:
        """Lo que admite el ayudante del objetivo (sus `min` y `max`)."""
        minimo, maximo = 0.0, 100.0
        estado = self._estado(CONF_OBJETIVO_CARGA)
        if estado is not None:
            try:
                minimo = min(max(float(estado.attributes.get("min", minimo)), 0.0), 100.0)
                maximo = min(max(float(estado.attributes.get("max", maximo)), minimo), 100.0)
            except (TypeError, ValueError):
                minimo, maximo = 0.0, 100.0
        return minimo, maximo

    def instalacion(self, clave: str) -> Any:
        """Un número de la instalación (del formulario), o su valor por defecto."""
        valor = self.opciones.get(clave)
        return INSTALACION_POR_DEFECTO[clave] if valor is None else valor

    def ajustes(self) -> plan.Ajustes:
        return plan.Ajustes(
            bateria=plan.Bateria.tipica(float(self.opciones.get(CONF_CAPACIDAD_BATERIA) or 10.0)),
            potencia_red=float(self.opciones.get(CONF_POTENCIA_RED) or 0.0),
            margen_prevision=float(self.opcion(CONF_MARGEN_PREVISION)),
            hora_decision=HORA_DECISION,
            fin_valle=FIN_VALLE,
            soc_maximo=self.limites_objetivo()[1],
            dias_correccion=float(self.opcion(CONF_DIAS_CORRECCION)),
            sol_termina=bool(self.opcion(CONF_SOL_TERMINA)),
        )

    # ── Lectura de las entradas ────────────────────────────────────────

    def _estado(self, clave: str) -> State | None:
        entity_id = self.opciones.get(clave)
        estado = self.hass.states.get(entity_id) if entity_id else None
        if estado is None or estado.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, "", "none"):
            return None
        return estado

    def _numero(self, clave: str) -> float | None:
        estado = self._estado(clave)
        if estado is None:
            return None
        try:
            return float(estado.state)
        except ValueError:
            return None

    def _binario(self, clave: str) -> bool | None:
        estado = self._estado(clave)
        if estado is None or estado.state not in (STATE_ON, STATE_OFF):
            return None
        return estado.state == STATE_ON

    def _encendido(self) -> bool | None:
        return self._binario(CONF_INTERRUPTOR_CARGA)

    def _consumo(self) -> float | None:
        """Lo que gasta ahora la casa, en kW (el sensor puede dar W o kW)."""
        estado = self._estado(CONF_CONSUMO)
        if estado is None:
            return None
        try:
            valor = float(estado.state)
        except ValueError:
            return None
        unidad = estado.attributes.get("unit_of_measurement")
        if unidad == "W":
            return max(valor, 0.0) / 1000
        return max(valor, 0.0) if unidad == "kW" else None

    def _consumo_medio(self, ahora: datetime) -> float | None:
        """La media del consumo de los últimos `CONSUMO_MEDIA` (las estufas
        van y vienen: así el motivo no cambia cada minuto)."""
        consumo = self._consumo()
        if consumo is not None:
            self._consumos.append((ahora, consumo))
        while self._consumos and ahora - self._consumos[0][0] > CONSUMO_MEDIA:
            self._consumos.popleft()
        if not self._consumos:
            return None
        return sum(valor for _cuando, valor in self._consumos) / len(self._consumos)

    def _soc(self) -> float | None:
        soc = self._numero(CONF_SOC)
        return soc if soc is not None and 0 <= soc <= 100 else None

    def _tramos(self) -> tuple[plan.Tramo, ...]:
        for indice, clave in enumerate(CONF_MINIMOS):
            valor = self._numero(clave)
            if valor is not None and 0 <= valor <= 100:
                self.minimos[indice] = valor
        return plan.tramos_2_0td(self.minimos)

    def _minimo_valle(self) -> float:
        valor = self._numero(CONF_MINIMO_VALLE)
        if valor is not None and 0 <= valor <= 100:
            self.minimo_valle = valor
        return self.minimo_valle

    def _sol(self, dia: date) -> list[float] | None:
        """El sol previsto de un día, del sensor de hoy o del de mañana: al
        poco de medianoche el de mañana aún trae el día que empieza."""
        for clave in (CONF_PREVISION_HOY, CONF_PREVISION_MANANA):
            estado = self._estado(clave)
            if estado is not None and (sol := sol_por_horas(estado.attributes, dia)) is not None:
                return sol
        return None

    def _precios(self) -> plan.Precios | None:
        """Los precios de la tarifa (€/kWh). None si falta Valle, Llano o
        Punta, o si alguna de sus entidades no da un precio: entonces se
        cubre solo la Punta. Sin entidad de excedentes, se cobran a 0."""
        valores: dict[str, float] = {}
        for campo, clave in (
            ("valle", CONF_PRECIO_VALLE),
            ("llano", CONF_PRECIO_LLANO),
            ("punta", CONF_PRECIO_PUNTA),
            ("excedentes", CONF_PRECIO_EXCEDENTES),
        ):
            if not self.opciones.get(clave) and clave == CONF_PRECIO_EXCEDENTES:
                valores[campo] = 0.0
                continue
            valor = self._numero(clave)
            if valor is None or not 0 <= valor < 10:
                return None
            valores[campo] = valor
        return plan.Precios(**valores)

    def _apuntar_dia(self, dia: date, con_periodos: bool) -> None:
        clave = dia.isoformat()
        if clave not in self.dias_tarifa:
            for viejo in sorted(self.dias_tarifa)[: max(0, len(self.dias_tarifa) + 1 - DIAS_TARIFA_GUARDADOS)]:
                del self.dias_tarifa[viejo]
        self.dias_tarifa[clave] = con_periodos

    def recalibrado(self) -> datetime | None:
        """La última vez que el BMS corrigió su SOC: al llenarse o al vaciarse."""
        return max((m for m in (self.ultima_llena, self.ultima_vacia) if m is not None), default=None)

    def deriva_medida(self) -> float | None:
        """Los puntos que el SOC del BMS marca por encima del SOC propio. None
        si no hay SOC propio, no da dato o la diferencia no es creíble."""
        soc, propio = self._soc(), self._numero(CONF_SOC_PROPIO)
        if soc is None or propio is None or not 0 <= propio <= 100 or soc - propio <= -DESVIO_IMPOSIBLE:
            return None
        return max(soc - propio, 0.0)

    def _apuntar_medida(self, ahora: datetime) -> None:
        medida = self.deriva_medida()
        if medida is None:
            return
        if (
            self.medida is None
            or abs(medida - self.medida[0]) >= CAMBIO_MEDIDA
            or not timedelta(0) <= ahora - self.medida[1] < REPASO_MEDIDA
        ):
            self.medida = (medida, dt_util.as_utc(ahora))

    def estimacion(self, ahora: datetime | None = None) -> tuple[float | None, float, float]:
        """Días desde la última carga completa (None: no se sabe), puntos que
        el SOC del BMS marca de más (la deriva) y el margen de esa deriva.

        Con SOC propio, la deriva es lo que los separa ahora: si alguien corrige
        el SOC del BMS, se ve al momento. Si falta, se cuenta por días desde la
        última medida o desde que el BMS corrigió su SOC (al llenarse o al
        vaciarse), lo más reciente."""
        ahora = ahora or _ahora()
        dias = None
        if self.ultima_llena is not None:
            dias = max((ahora - self.ultima_llena).total_seconds() / 86400, 0.0)
        if (medida := self.deriva_medida()) is not None:
            return dias, medida, MARGEN_MEDIDA
        desde, puntos, margen = self.recalibrado(), 0.0, 0.0
        if self.medida is not None and self.opciones.get(CONF_SOC_PROPIO) and (
            desde is None or self.medida[1] > desde
        ):
            (puntos, desde), margen = self.medida, MARGEN_MEDIDA
        if desde is None:
            return dias, 0.0, 0.0
        por_dias = max((ahora - desde).total_seconds() / 86400, 0.0) * float(self.opcion(CONF_DERIVA))
        return dias, puntos + por_dias, margen + por_dias * MARGEN_DERIVA

    def soc_estimado(self) -> dict[str, float | str | None]:
        """El SOC real estimado (el del BMS menos la deriva), con su margen."""
        soc = self._soc()
        _dias, deriva, margen = self.estimacion()
        origen = "por_dias" if self.deriva_medida() is None else "medida"
        if soc is None:
            return {
                "estimado": None,
                "soc_bms": None,
                "origen_deriva": origen,
                "ultima_vacia": None if self.ultima_vacia is None else self.ultima_vacia.isoformat(),
                "deriva": round(deriva, 1),
                "margen": round(margen, 1),
            }
        real = max(soc - deriva, 0.0)
        return {
            "estimado": round(real, 1),
            "soc_bms": soc,
            "origen_deriva": origen,
            "ultima_vacia": None if self.ultima_vacia is None else self.ultima_vacia.isoformat(),
            "deriva": round(deriva, 1),
            "margen": round(margen, 1),
            "minimo": round(max(real - margen, 0.0), 1),
            "maximo": round(min(real + margen, soc), 1),
        }

    def _leer(self, ahora: datetime) -> plan.Lectura:
        local = dt_util.as_local(ahora)
        hoy = local.date()
        manana = hoy + timedelta(days=1)
        con_periodos_hoy = self._binario(CONF_TARIFA_HOY)
        if con_periodos_hoy is not None:
            self._apuntar_dia(hoy, con_periodos_hoy)
        # Sin sensor para mañana, sale del calendario de la tarifa.
        if self.opciones.get(CONF_TARIFA_MANANA):
            con_periodos_manana = self._binario(CONF_TARIFA_MANANA)
        else:
            con_periodos_manana = plan.dia_con_periodos(manana)
        prudencia = float(self.opcion(CONF_PRUDENCIA))
        dias, deriva, _margen = self.estimacion(ahora)
        return plan.Lectura(
            ahora=local,
            tramos=self._tramos(),
            soc=self._soc(),
            con_periodos_hoy=con_periodos_hoy,
            con_periodos_manana=con_periodos_manana,
            sol_hoy=self._sol(hoy),
            sol_manana=self._sol(manana),
            consumo=self.perfiles[LABORABLE].prevision(prudencia),
            consumo_valle=self.perfiles[VALLE_ENTERO].prevision(prudencia),
            consumo_medio=self.perfiles[LABORABLE].prevision(),
            consumo_valle_medio=self.perfiles[VALLE_ENTERO].prevision(),
            soc_minimo_valle=self._minimo_valle(),
            precios=self._precios(),
            deriva=deriva,
            dias_sin_llenar=dias,
            consumo_ahora=self._consumo_medio(ahora),
        )

    # ── Ciclo ──────────────────────────────────────────────────────────

    @callback
    def _al_tocar(self, _ahora: datetime) -> None:
        self.async_actualizar()

    @callback
    def _al_cambiar(self, _event: Event) -> None:
        self.async_actualizar()

    @callback
    def _al_cambiar_bateria(self, _event: Event) -> None:
        """La celda o la corriente: solo la vigilancia, sin volver a decidir."""
        antes = (self.ultima_llena, self.sin_arrancar)
        ahora = _ahora()
        self._vigilar_llena(ahora)
        self._vigilar_carga(ahora)
        if (self.ultima_llena, self.sin_arrancar) != antes:
            self.async_actualizar()

    @callback
    def async_actualizar(self) -> None:
        ahora = _ahora()
        self._vigilar_llena(ahora)
        self._vigilar_vacia(ahora)
        self._apuntar_medida(ahora)
        self._quizas_buscar_llena()
        self._quizas_buscar_vacia()
        lectura = self._leer(ahora)
        self.decision = plan.decidir(lectura, self.ajustes(), self.memoria)
        self._avisar_anula()
        self._avisar_inversor()
        if self.memoria.noche != self._noche_encendidos:
            self._noche_encendidos, self.encendidos, self._aviso_tope = self.memoria.noche, 0, False
        if self.control:
            self._mandar(ahora)
        self._vigilar_carga(ahora)
        self._quizas_aprender(ahora)
        self._guardar()
        async_dispatcher_send(self.hass, senal_actualizado(self.entry.entry_id))

    def _avisar_anula(self) -> None:
        """Si el interruptor que puede apagar la carga está encendido cuando se
        va a cargar, se dice en el motivo (y una vez en el registro)."""
        if not self.opciones.get(CONF_ANULA_CARGA) or not self._binario(CONF_ANULA_CARGA):
            self._aviso_anula = False
            return
        if not (self.decision.cargar or self.decision.estado == plan.CARGARA):
            return
        estado = self._estado(CONF_ANULA_CARGA)
        nombre = estado.name if estado is not None else self.opciones[CONF_ANULA_CARGA]
        # Al principio: el sensor del motivo se queda con 255 caracteres.
        self.decision.motivo = f"Ojo: «{nombre}» está encendido y puede apagar la carga. {self.decision.motivo}"
        if not self._aviso_anula:
            self._aviso_anula = True
            _LOGGER.warning("Carga Valle: «%s» está encendido y puede apagar la carga desde la red", nombre)

    def _parado(self) -> str | None:
        """El estado del inversor si es uno en el que no carga (standby)."""
        estado = self._estado(CONF_ESTADO_INVERSOR)
        if estado is None or estado.state.lower() not in ESTADOS_PARADO:
            return None
        return estado.state

    def _avisar_inversor(self) -> None:
        """Si el inversor está parado cuando toca o va a tocar cargar, el
        motivo lo dice (y una vez en el registro): así la carga no arranca."""
        self.inversor_parado = parado = self._parado()
        if parado is None:
            self._aviso_parado = False
            return
        if not (self.decision.cargar or self.decision.estado == plan.CARGARA):
            return
        self.decision.motivo = (
            f"Ojo: el inversor está en «{parado}» y así no carga desde la red. {self.decision.motivo}"
        )
        if not self._aviso_parado:
            self._aviso_parado = True
            _LOGGER.warning("Carga Valle: el inversor está en «%s» y así no carga desde la red", parado)

    # ── La batería por dentro ──────────────────────────────────────────

    def _vigilar_llena(self, ahora: datetime) -> None:
        """Apunta una carga completa: la celda más alta en su umbral un rato."""
        celda = self._numero(CONF_CELDA_MAXIMA)
        if celda is None:
            return  # sin dato no se sabe: se sigue contando desde el que había
        self._vigilar_flotacion(ahora, celda)
        if celda < float(self.instalacion(CONF_TENSION_LLENA)):
            self._llena_desde = None
            return
        if self._llena_desde is None:
            self._llena_desde = ahora
        if ahora - self._llena_desde >= CONFIRMA_LLENA and (
            self.ultima_llena is None or self.ultima_llena < self._llena_desde
        ):  # se apunta cuando empezó a estar llena
            self.ultima_llena = dt_util.as_utc(self._llena_desde)
            _LOGGER.info("Carga Valle: batería llena (celda más alta a %.3f V)", celda)

    def _vigilar_flotacion(self, ahora: datetime, celda: float) -> None:
        """También está llena si, con la carga desde la red encendida, ya casi no
        entra corriente: tras llenarse, el BMS pide menos voltaje (flotación)
        hasta que el SOC baja bastante, y la celda no llega a su umbral."""
        soc, corriente = self._soc(), self._corriente()
        if (
            not self._encendido()
            or soc is None
            or corriente is None
            or soc < SOC_FLOTACION
            or celda < float(self.instalacion(CONF_TENSION_LLENA)) - TENSION_FLOTACION
            or not 0 <= corriente < float(self.instalacion(CONF_CORRIENTE_MINIMA))
        ):
            self._flota_desde = None
            return
        if self._flota_desde is None:
            self._flota_desde = ahora
        if ahora - self._flota_desde >= CONFIRMA_FLOTACION and (
            self.ultima_llena is None or self.ultima_llena < self._flota_desde
        ):
            self.ultima_llena = dt_util.as_utc(self._flota_desde)
            _LOGGER.info(
                "Carga Valle: batería llena (en flotación: el BMS al %.0f %% y entran %.1f A)", soc, corriente
            )

    def _vigilar_vacia(self, ahora: datetime) -> None:
        """Apunta cuándo se vació: el SOC del BMS a 0 % un rato (lo pone ahí
        al llegar la celda más baja a su voltaje de vacía, y corrige su SOC)."""
        soc = self._soc()
        if soc is None:
            return
        if soc > SOC_VACIA:
            self._vacia_desde = None
            return
        if self._vacia_desde is None:
            self._vacia_desde = ahora
        if ahora - self._vacia_desde >= CONFIRMA_LLENA and (
            self.ultima_vacia is None or self.ultima_vacia < self._vacia_desde
        ):
            self.ultima_vacia = dt_util.as_utc(self._vacia_desde)
            _LOGGER.info("Carga Valle: batería vacía (el BMS a %.0f %%): la deriva vuelve a contar desde aquí", soc)

    def _quizas_buscar_vacia(self) -> None:
        """Sin vaciado apuntado, el último del historial (una vez)."""
        if self._buscada_vacia or self.ultima_vacia is not None or not self.opciones.get(CONF_SOC):
            return
        self._buscada_vacia = True
        self.entry.async_create_background_task(
            self.hass, self._async_buscar_vacia(), f"{DOMAIN} último vaciado", eager_start=False
        )

    async def _async_buscar_vacia(self) -> None:
        fin = _ahora()
        try:
            horas = await leer_minimos(self.hass, self.opciones[CONF_SOC], fin - timedelta(days=DIAS_BUSCA_LLENA), fin)
        except Exception as error:  # noqa: BLE001 - el recorder puede fallar de muchas formas
            _LOGGER.warning("Carga Valle: no se ha podido buscar el último vaciado en el historial: %s", error)
            return
        vacias = [inicio for inicio, minimo in (horas or {}).items() if minimo <= SOC_VACIA]
        if vacias and self.ultima_vacia is None:
            # Se sabe la hora, no el minuto: el final, para no quitar de menos.
            self.ultima_vacia = dt_util.as_utc(min(max(vacias) + timedelta(hours=1), fin))
            self.async_actualizar()

    def _quizas_buscar_llena(self) -> None:
        """Sin carga completa apuntada, la última del historial (una vez)."""
        if self._buscada_llena or self.ultima_llena is not None or not self.opciones.get(CONF_CELDA_MAXIMA):
            return
        self._buscada_llena = True
        self.entry.async_create_background_task(
            self.hass, self._async_buscar_llena(), f"{DOMAIN} última carga completa", eager_start=False
        )

    async def _async_buscar_llena(self) -> None:
        fin = _ahora()
        try:
            horas = await leer_maximos(
                self.hass, self.opciones[CONF_CELDA_MAXIMA], fin - timedelta(days=DIAS_BUSCA_LLENA), fin
            )
        except Exception as error:  # noqa: BLE001 - el recorder puede fallar de muchas formas
            _LOGGER.warning("Carga Valle: no se ha podido buscar la última carga completa en el historial: %s", error)
            return
        umbral = float(self.instalacion(CONF_TENSION_LLENA))
        llenas = [inicio for inicio, maximo in (horas or {}).items() if maximo >= umbral]
        if llenas and self.ultima_llena is None:
            # Se sabe la hora, no el minuto: el principio, por si acaso.
            self.ultima_llena = dt_util.as_utc(max(llenas))
            self.async_actualizar()

    def _corriente(self) -> float | None:
        """La corriente de la batería, positiva cargando."""
        corriente = self._numero(CONF_CORRIENTE)
        if corriente is None:
            return None
        return -corriente if self.opciones.get(CONF_CARGA_NEGATIVA) else corriente

    def _debe_cargar(self, ahora: datetime) -> bool:
        """Si, con la carga encendida, la batería tiene que estar cargando: es
        Valle, falta bastante para el objetivo y no está llena."""
        local = dt_util.as_local(ahora)
        if local.hour >= FIN_VALLE and self._binario(CONF_TARIFA_HOY) is not False:
            return False
        soc, objetivo = self._soc(), self._numero(CONF_OBJETIVO_CARGA)
        if soc is None or objetivo is None or objetivo - soc <= 3:
            return False
        celda = self._numero(CONF_CELDA_MAXIMA)
        if celda is not None and celda >= float(self.instalacion(CONF_TENSION_LLENA)):
            return False
        if self.inversor_parado is not None:
            return True  # parado no carga, gaste lo que gaste la casa
        # Si la casa se come lo que se puede importar, no carga, pero no es
        # que no arranque: el motivo lo explica (17-dic).
        potencia = float(self.opciones.get(CONF_POTENCIA_RED) or 0.0)
        consumo = self._consumo()
        self.limitada_por_casa = potencia > 0 and consumo is not None and potencia - consumo < LIBRE_MINIMO
        return not self.limitada_por_casa

    def _vigilar_carga(self, ahora: datetime) -> None:
        """Con la carga desde la red encendida y tocando cargar, la batería
        tiene que cargar al cabo de la espera; si no, avisa (una vez cada 12 h)."""
        corriente = self._corriente()
        if corriente is not None and corriente >= float(self.instalacion(CONF_CORRIENTE_MINIMA)):
            self._carga_vista = ahora
        self.limitada_por_casa = False
        self.inversor_parado = self._parado()
        if not self._encendido() or not self.opciones.get(CONF_CORRIENTE):
            self._encendida_en = self._debe_desde = None
            self.sin_arrancar, self.sin_arrancar_desde = False, None
            return
        if self._encendida_en is None:
            self._encendida_en = ahora
        if not self._debe_cargar(ahora):
            self._debe_desde = None
            self.sin_arrancar, self.sin_arrancar_desde = False, None
            return
        if self._debe_desde is None:
            self._debe_desde = ahora
        desde = max(self._encendida_en, self._debe_desde, self._carga_vista or self._encendida_en)
        espera = timedelta(minutes=float(self.instalacion(CONF_ESPERA_ARRANQUE)))
        if ahora - desde < espera:
            self.sin_arrancar, self.sin_arrancar_desde = False, None
            return
        if not self.sin_arrancar:
            self.sin_arrancar, self.sin_arrancar_desde = True, desde
        parada = self._carga_vista is not None and self._carga_vista > self._encendida_en
        # Un aviso cada 12 h como mucho; el del inversor parado, aparte (es
        # otra causa: sale aunque ya se avisara de que no carga).
        ultimo = self._avisado_parado_en if self.inversor_parado else self._avisado_en
        if ultimo is None or ahora - ultimo >= timedelta(hours=12):
            if self.inversor_parado:
                self._avisado_parado_en = ahora
            else:
                self._avisado_en = ahora
            self.hass.async_create_task(self._async_avisar(corriente, parada), name=f"{DOMAIN} aviso")

    def texto_aviso(self, corriente: float | None, parada: bool) -> tuple[str, str]:
        """Título y mensaje del aviso de que la batería no carga."""
        minutos = float(self.instalacion(CONF_ESPERA_ARRANQUE))
        interruptor = self._estado(CONF_INTERRUPTOR_CARGA)
        nombre = interruptor.name if interruptor is not None else self.opciones[CONF_INTERRUPTOR_CARGA]
        if parado := self.inversor_parado:
            inversor = self._estado(CONF_ESTADO_INVERSOR)
            titulo = f"Carga Valle: el inversor está en «{parado}» y no carga"
            lineas = [
                f"«{nombre}» está encendido, pero «{inversor.name if inversor else parado}» está en «{parado}»: "
                "así el inversor no carga desde la red. No se arregla volviendo a encender la carga; "
                "hay que sacar al inversor de ese estado (o esperar a que lo haga solo, a menudo con el sol)."
            ]
        elif parada:
            titulo = "Carga Valle: la carga desde la red se ha parado"
            lineas = [f"«{nombre}» sigue encendido, pero la batería lleva {minutos:.0f} min sin cargar."]
        else:
            titulo = "Carga Valle: la carga desde la red no arranca"
            lineas = [f"«{nombre}» lleva {minutos:.0f} min encendido y la batería no carga."]
        def numero(valor: float | None, formato: str) -> str:
            return "sin dato" if valor is None else format(valor, formato).replace(".", ",")

        lineas.append(
            f"Corriente: {numero(corriente, '.1f')} A; SOC del BMS: {numero(self._soc(), '.0f')} %; "
            f"objetivo: {numero(self._numero(CONF_OBJETIVO_CARGA), '.0f')} %."
        )
        if potencia := float(self.opciones.get(CONF_POTENCIA_RED) or 0.0):
            consumo = self._consumo()
            gasta = "sin dato" if consumo is None else f"{numero(consumo, '.2f')} kW"
            lineas.append(f"Consumo de la casa: {gasta}; se pueden importar {numero(potencia, '.2f')} kW.")
        for entity_id in self.opciones.get(CONF_AVISO_ENTIDADES) or []:
            estado = self.hass.states.get(entity_id)
            if estado is not None:
                unidad = estado.attributes.get("unit_of_measurement")
                lineas.append(f"{estado.name}: {estado.state}{f' {unidad}' if unidad else ''}")
        return titulo, "\n".join(lineas)

    async def _async_avisar(self, corriente: float | None, parada: bool) -> None:
        titulo, mensaje = self.texto_aviso(corriente, parada)
        _LOGGER.warning("%s. %s", titulo, mensaje.replace("\n", " "))
        llamadas: list[tuple[str, str, dict[str, Any]]] = [
            (
                "persistent_notification",
                "create",
                {"title": titulo, "message": mensaje, "notification_id": f"{DOMAIN}_sin_arrancar"},
            )
        ]
        if destino := self.opciones.get(CONF_AVISO):
            if self.hass.states.get(destino) is not None:
                envio = {ATTR_ENTITY_ID: destino, "title": titulo, "message": mensaje}
                llamadas.append(("notify", "send_message", envio))
            else:  # un servicio notify.<nombre> de los de siempre
                llamadas.append(("notify", destino.split(".", 1)[-1], {"title": titulo, "message": mensaje}))
        for dominio, servicio, datos in llamadas:
            try:
                await self.hass.services.async_call(dominio, servicio, datos, blocking=True)
            except (HomeAssistantError, vol.Invalid) as error:
                _LOGGER.warning("Carga Valle: no se ha podido avisar por %s.%s: %s", dominio, servicio, error)

    def _mandar(self, ahora: datetime) -> None:
        """Si toca cargar: la consigna al ayudante y, si la carga está
        apagada, encenderla. Nunca apaga nada ni baja el objetivo de una
        carga en marcha."""
        decision = self.decision
        if not decision.cargar or decision.consigna is None:
            return
        encendido = self._encendido()
        actual = self._numero(CONF_OBJETIVO_CARGA)
        if encendido is None or actual is None:
            return  # no disponibles: se vuelve a mirar en la próxima vuelta
        if self._orden_en is not None and ahora - self._orden_en < MARGEN_ORDEN:
            return
        minimo, maximo = self.limites_objetivo()
        consigna = min(max(float(decision.consigna), minimo), maximo)
        if encendido:
            # Ya carga: solo se sube el objetivo si se queda corto.
            if actual < consigna - 0.5:
                self._ordenar(consigna, encender=False)
            return
        if self.encendidos >= MAX_ENCENDIDOS:
            if not self._aviso_tope:
                self._aviso_tope = True
                _LOGGER.warning(
                    "Carga Valle: la carga desde la red se ha apagado %d veces antes de llegar al %.0f %%; "
                    "esta noche ya no se vuelve a encender",
                    self.encendidos,
                    consigna,
                )
            return
        if self._encendido_en is not None and ahora - self._encendido_en < REINTENTO:
            return
        self._encendido_en = ahora
        self.encendidos += 1
        # El objetivo antes que el interruptor: lo que hay detrás de él lo
        # mira al encenderse.
        self._ordenar(consigna if abs(actual - consigna) >= 0.5 else None, encender=True)

    def _ordenar(self, consigna: float | None, *, encender: bool) -> None:
        self._orden_en = _ahora()
        _LOGGER.info("Carga Valle: %s", self.decision.motivo)
        self.hass.async_create_task(self._async_ordenar(consigna, encender), name=f"{DOMAIN} orden")

    async def _async_ordenar(self, consigna: float | None, encender: bool) -> None:
        objetivo = self.opciones[CONF_OBJETIVO_CARGA]
        interruptor = self.opciones[CONF_INTERRUPTOR_CARGA]
        try:
            if consigna is not None:
                await self.hass.services.async_call(
                    objetivo.split(".")[0], "set_value", {ATTR_ENTITY_ID: objetivo, "value": consigna}, blocking=True
                )
            if encender:
                await self.hass.services.async_call(
                    "homeassistant", SERVICE_TURN_ON, {ATTR_ENTITY_ID: interruptor}, blocking=True
                )
        except HomeAssistantError as error:
            _LOGGER.warning("Carga Valle: no se ha podido mandar la carga: %s", error)

    # ── Aprendizaje del consumo ────────────────────────────────────────

    def _tipo_de(self, dia: date) -> str:
        con_periodos = self.dias_tarifa.get(dia.isoformat())
        if con_periodos is None:
            con_periodos = plan.dia_con_periodos(dia)
        return LABORABLE if con_periodos else VALLE_ENTERO

    def _quizas_aprender(self, ahora: datetime) -> None:
        if self._aprendiendo or not self.opciones.get(CONF_CONSUMO):
            return
        if self._aprender_en is not None and ahora < self._aprender_en:
            return
        local = dt_util.as_local(ahora)
        ayer = (local.date() - timedelta(days=1)).isoformat()
        if self.aprendido_hasta is not None and (self.aprendido_hasta >= ayer or local.time() < APRENDER_DESDE):
            return
        self._aprendiendo = True
        self._aprender_en = ahora + REINTENTO_APRENDER
        # Sin arranque inmediato: que no empiece a mitad de esta decisión.
        self.entry.async_create_background_task(
            self.hass, self._async_aprender(local), f"{DOMAIN} aprender", eager_start=False
        )

    async def _async_aprender(self, local: datetime) -> None:
        """Aprende los días que faltan hasta ayer (al darse de alta, las
        últimas cuatro semanas)."""
        try:
            hoy = local.date()
            primero = hoy - timedelta(days=DIAS_SEMILLA)
            if self.aprendido_hasta is None:
                self.perfiles = {tipo: plan.Perfil() for tipo in self.perfiles}
            else:
                primero = max(primero, date.fromisoformat(self.aprendido_hasta) + timedelta(days=1))
            if primero >= hoy:
                return
            try:
                horas = await leer_consumo(
                    self.hass,
                    self.opciones[CONF_CONSUMO],
                    dt_util.start_of_local_day(primero),
                    dt_util.start_of_local_day(hoy),
                )
            except Exception as error:  # noqa: BLE001 - el recorder puede fallar de muchas formas
                # Se vuelve a intentar en un rato; el aviso, solo la primera vez.
                (_LOGGER.debug if self._aviso_aprender else _LOGGER.warning)(
                    "Carga Valle: no se ha podido leer el consumo del historial: %s", error
                )
                self._aviso_aprender = True
                return
            self._aviso_aprender = False
            if horas is None:
                return  # sin recorder: se vuelve a intentar más tarde
            if horas:
                self._aviso_sin_datos = False
            elif not self._aviso_sin_datos:
                self._aviso_sin_datos = True
                _LOGGER.warning(
                    "Carga Valle: el recorder no tiene estadísticas horarias de %s del %s al %s y ese consumo "
                    "no se aprende (el sensor necesita state_class: measurement y unidad W o kW)",
                    self.opciones[CONF_CONSUMO],
                    primero.isoformat(),
                    (hoy - timedelta(days=1)).isoformat(),
                )
            por_dia: dict[date, list[float | None]] = {}
            for inicio, kwh in horas.items():
                hora = dt_util.as_local(inicio)
                fila = por_dia.setdefault(hora.date(), [None] * 24)
                anterior = fila[hora.hour]
                fila[hora.hour] = kwh if anterior is None else anterior + kwh
            dia = primero
            while dia < hoy:
                valores = por_dia.get(dia, [None] * 24)
                if dia == hoy - timedelta(days=1) and valores[23] is None and local.time() < ESPERA_ULTIMA_HORA:
                    break  # aún no está su última hora: se vuelve a intentar
                if sum(valor is not None for valor in valores) >= HORAS_MINIMAS:
                    self.perfiles[self._tipo_de(dia)].aprende(valores)
                self.aprendido_hasta = dia.isoformat()
                dia += timedelta(days=1)
        finally:
            self._aprendiendo = False
        self.async_actualizar()  # decide con lo aprendido y lo guarda

    # ── Para los sensores y el diagnóstico ─────────────────────────────

    def consumo_de_dia(self) -> float:
        """kWh previstos de 08 a 24 en un día con periodos (con la prudencia)."""
        prevision = self.perfiles[LABORABLE].prevision(float(self.opcion(CONF_PRUDENCIA)))
        return round(sum(prevision[FIN_VALLE:]), 2)

    def perfil_atributos(self) -> dict[str, Any]:
        """Los perfiles en W por hora: la previsión (con la prudencia) y la media."""
        prudencia = float(self.opcion(CONF_PRUDENCIA))
        salida: dict[str, Any] = {}
        for tipo, perfil in self.perfiles.items():
            salida[tipo] = [round(kwh * 1000) for kwh in perfil.prevision(prudencia)]
            salida[f"{tipo}_media"] = [round(kwh * 1000) for kwh in perfil.prevision(0.0)]
            salida[f"dias_{tipo}"] = perfil.dias
        salida["prudencia"] = prudencia
        salida["aprendido_hasta"] = self.aprendido_hasta
        return salida

    def diagnostico(self) -> dict[str, Any]:
        return {
            "decision": {
                "estado": self.decision.estado,
                "cargar": self.decision.cargar,
                "motivo": self.decision.motivo,
                "consigna": self.decision.consigna,
                "datos": self.decision.datos,
            },
            "memoria": self.memoria.a_dict(),
            "ajustes": {clave: str(valor) for clave, valor in self.ajustes().__dict__.items()},
            "perfiles": {tipo: perfil.a_dict() for tipo, perfil in self.perfiles.items()},
            "aprendido_hasta": self.aprendido_hasta,
            "dias_tarifa": self.dias_tarifa,
            "minimos": self.minimos,
            "minimo_valle": self.minimo_valle,
            "encendidos_esta_noche": self.encendidos,
            "ultima_llena": None if self.ultima_llena is None else self.ultima_llena.isoformat(),
            "ultima_vacia": None if self.ultima_vacia is None else self.ultima_vacia.isoformat(),
            "deriva_medida": self.deriva_medida(),
            "ultima_medida": None if self.medida is None else [self.medida[0], self.medida[1].isoformat()],
            "estimacion": dict(zip(("dias", "deriva", "margen"), self.estimacion(), strict=True)),
            "vigilancia": {
                "sin_arrancar": self.sin_arrancar,
                "sin_arrancar_desde": None if self.sin_arrancar_desde is None else self.sin_arrancar_desde.isoformat(),
                "encendida_en": None if self._encendida_en is None else self._encendida_en.isoformat(),
                "carga_vista": None if self._carga_vista is None else self._carga_vista.isoformat(),
                "avisado_en": None if self._avisado_en is None else self._avisado_en.isoformat(),
                "inversor_parado": self.inversor_parado,
                "avisado_parado_en": None if self._avisado_parado_en is None else self._avisado_parado_en.isoformat(),
            },
            "fuentes": {
                clave: (None if (estado := self._estado(clave)) is None else estado.state) for clave in FUENTES
            },
        }
