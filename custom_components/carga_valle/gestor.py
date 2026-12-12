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
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
import json
import logging
from typing import Any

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
    AJUSTES_POR_DEFECTO,
    APRENDER_DESDE,
    CONF_CAPACIDAD_BATERIA,
    CONF_CONSUMO,
    CONF_CONTROL,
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
    CONF_TARIFA_HOY,
    CONF_TARIFA_MANANA,
    DIAS_SEMILLA,
    DIAS_TARIFA_GUARDADOS,
    DOMAIN,
    ESPERA_ULTIMA_HORA,
    FIN_VALLE,
    FUENTES,
    HORA_DECISION,
    HORAS_MINIMAS,
    INTERVALO,
    MARGEN_ORDEN,
    MAX_ENCENDIDOS,
    MINIMO_VALLE_POR_DEFECTO,
    MINIMOS_POR_DEFECTO,
    REINTENTO,
    REINTENTO_APRENDER,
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

    def ajustes(self) -> plan.Ajustes:
        return plan.Ajustes(
            bateria=plan.Bateria.tipica(float(self.opciones.get(CONF_CAPACIDAD_BATERIA) or 10.0)),
            potencia_red=float(self.opciones.get(CONF_POTENCIA_RED) or 0.0),
            margen_prevision=float(self.opcion(CONF_MARGEN_PREVISION)),
            hora_decision=HORA_DECISION,
            fin_valle=FIN_VALLE,
            soc_maximo=self.limites_objetivo()[1],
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
            soc_minimo_valle=self._minimo_valle(),
            precios=self._precios(),
        )

    # ── Ciclo ──────────────────────────────────────────────────────────

    @callback
    def _al_tocar(self, _ahora: datetime) -> None:
        self.async_actualizar()

    @callback
    def _al_cambiar(self, _event: Event) -> None:
        self.async_actualizar()

    @callback
    def async_actualizar(self) -> None:
        ahora = _ahora()
        lectura = self._leer(ahora)
        self.decision = plan.decidir(lectura, self.ajustes(), self.memoria)
        if self.memoria.noche != self._noche_encendidos:
            self._noche_encendidos, self.encendidos, self._aviso_tope = self.memoria.noche, 0, False
        if self.control:
            self._mandar(ahora)
        self._quizas_aprender(ahora)
        self._guardar()
        async_dispatcher_send(self.hass, senal_actualizado(self.entry.entry_id))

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
            "fuentes": {
                clave: (None if (estado := self._estado(clave)) is None else estado.state) for clave in FUENTES
            },
        }
