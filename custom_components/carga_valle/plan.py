"""La decisión: hasta qué SOC cargar la batería desde la red en Valle. Sin
Home Assistant.

Los días con periodos, al empezar el Valle de madrugada, se simula el día
hora a hora con el sol y el consumo previstos y se busca el SOC más bajo al
acabar el Valle con el que la simulación no importa en Punta (o, si los
precios lo piden, tampoco en Llano; docs/DECISIONES.md §3). Si la batería
ya llega, no se carga.

- `simula_dia` es el modelo: el sol que sobra carga la batería; lo que falta
  sale de ella hasta el SOC mínimo del tramo del inversor y el resto, de la
  red; parada, la batería pierde un poco cada hora.
- `objetivo` busca con él el SOC que hace falta.
- `planear` lo junta para una noche: objetivo, lo que cabe cargar y lo que se
  importaría con y sin carga.
- `decidir` dice en cada momento qué hacer y por qué. De madrugada decide;
  de día enseña lo que hará la noche siguiente con la previsión de ese
  momento.
- `Perfil` aprende el consumo de la casa hora a hora y lo prevé con
  prudencia: la media más unas desviaciones (docs/DECISIONES.md §4).
- `a_cubrir` mira con los precios en qué periodos compensa no importar:
  la Punta, también el Llano o ninguno (docs/DECISIONES.md §3).

El SOC que llega es el del BMS, que con los días se desvía hacia arriba y
solo se corrige al llenarse la batería (docs/DECISIONES.md §9). `decidir`
simula con el SOC estimado (el leído menos la deriva), escribe la consigna en
la escala del BMS, que es con la que la casa corta la carga, y pide una carga
de corrección hasta llenarla si hace demasiados días que no se llena y el sol
no lo va a hacer.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import math
from typing import Any

# ── Periodos de la tarifa ──
VALLE = "valle"
LLANO = "llano"
PUNTA = "punta"
PERIODOS = (VALLE, LLANO, PUNTA)

# Un día con periodos de la tarifa 2.0TD (península y Baleares): a qué hora
# empieza cada periodo. Sábados, domingos y festivos de tarifa son Valle las
# 24 horas.
PERIODOS_2_0TD: tuple[tuple[int, str], ...] = (
    (0, VALLE),
    (8, LLANO),
    (10, PUNTA),
    (14, LLANO),
    (18, PUNTA),
    (22, LLANO),
)

# ── Estados (sensor «Estado») ──
ESPERANDO = "esperando"
CARGARA = "cargara"
CARGANDO = "cargando"
CARGADA = "cargada"
NO_HACE_FALTA = "no_hace_falta"
DIA_VALLE = "dia_valle"
SIN_DATOS = "sin_datos"
ESTADOS = (ESPERANDO, CARGARA, CARGANDO, CARGADA, NO_HACE_FALTA, DIA_VALLE, SIN_DATOS)

# Importación que se da por nula (kWh): no se carga por migajas.
TOLERANCIA = 0.05
# Al elegir hasta dónde cargar, cada kWh de más tiene que evitar al menos esta
# parte de kWh de importación en lo que se cubre.
ESFUERZO = 0.1
# SOC simulado a partir del cual se da la batería por llena (con el sol).
LLENA = 99.0
# Carga de corrección con el sol: puntos de más sobre lo justo para que el sol
# (ya con su margen) la termine de llenar, y días de más sin llenarse a partir
# de los que se llena desde la red sin mirar el sol.
MARGEN_SOL = 5.0
DIAS_TOPE_SOL = 2.0
# Puntos que tienen que faltar para empezar a cargar (una carga ya acabada no
# se repite porque la batería pierda un poco parada).
HISTERESIS = 1.0
# Consumo previsto donde aún no se ha aprendido nada (kWh en una hora).
CONSUMO_INICIAL = 0.4
# Peso de cada día nuevo en las medias móviles del consumo.
PESO = 0.2

# Festivos nacionales de fecha fija (mes, día): en la 2.0TD son Valle las 24
# horas, como sábados y domingos.
FESTIVOS_TARIFA = ((1, 1), (1, 6), (5, 1), (8, 15), (10, 12), (11, 1), (12, 6), (12, 8), (12, 25))


def dia_con_periodos(dia: date) -> bool:
    """Si un día tiene Punta y Llano (de lunes a viernes, salvo los festivos
    de tarifa). Para los días pasados que no se vieron y para mañana si no
    hay un sensor que lo diga."""
    return dia.weekday() < 5 and (dia.month, dia.day) not in FESTIVOS_TARIFA


# ── La batería y los tramos del inversor ─────────────────────────────


@dataclass(frozen=True)
class Bateria:
    """Cómo se mueve el SOC: kWh por cada punto (1 %) y lo que pierde parada.

    Los tres kWh por punto no son iguales por las pérdidas: cargar con sol
    pierde poco, cargar desde la red bastante más y, al descargar, a la casa
    llega menos de lo que se guardó.
    """

    kwh_sol: float  # sol sobrante que sube un punto
    kwh_red: float  # red que sube un punto al cargar desde ella
    kwh_casa: float  # lo que recibe la casa por cada punto que baja
    drenaje: float  # puntos por hora que baja parada (consumo del inversor)

    @classmethod
    def tipica(cls, capacidad: float, consumo_propio: float = 50.0) -> Bateria:
        """Valores típicos de un inversor híbrido para una batería de
        `capacidad` kWh: 98 % de rendimiento cargando con sol, 90 % cargando
        desde la red, 94 % descargando y `consumo_propio` W con la batería
        parada."""
        punto = capacidad / 100
        return cls(punto / 0.98, punto / 0.90, punto * 0.94, consumo_propio / 1000 / punto)


@dataclass(frozen=True)
class Tramo:
    """Un tramo del inversor: desde qué hora, en qué periodo de la tarifa y
    hasta qué SOC deja bajar la batería en él (100: no descarga)."""

    inicio: int
    periodo: str
    soc_minimo: float


def tramos_2_0td(minimos: Sequence[float]) -> tuple[Tramo, ...]:
    """Los seis tramos de un día con periodos, con el SOC mínimo de cada uno."""
    return tuple(Tramo(hora, periodo, float(m)) for (hora, periodo), m in zip(PERIODOS_2_0TD, minimos, strict=True))


def dia_de_valle(soc_minimo: float = 100.0) -> tuple[Tramo, ...]:
    """Un día de Valle las 24 horas (sábado, domingo o festivo de tarifa)."""
    return (Tramo(0, VALLE, soc_minimo),)


def tramos_reales(tramos: Sequence[Tramo], deriva: float) -> tuple[Tramo, ...]:
    """Los tramos con el SOC mínimo en la escala real: el inversor para de
    descargar cuando el BMS marca el mínimo, y el BMS marca `deriva` puntos de
    más. Un mínimo de 100 (no descargar) se queda en 100."""
    return tuple(
        t if t.soc_minimo >= 100 else Tramo(t.inicio, t.periodo, max(t.soc_minimo - deriva, 0.0)) for t in tramos
    )


def por_horas(tramos: Sequence[Tramo]) -> list[Tramo]:
    """El tramo que rige en cada una de las 24 horas del día."""
    ordenados = sorted(tramos, key=lambda t: t.inicio)
    # Antes del primero sigue el último del día anterior.
    vigente, siguiente, salida = ordenados[-1], 0, []
    for hora in range(24):
        while siguiente < len(ordenados) and ordenados[siguiente].inicio <= hora:
            vigente = ordenados[siguiente]
            siguiente += 1
        salida.append(vigente)
    return salida


# ── Los precios ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Precios:
    """€/kWh de cada periodo y lo que se cobra por cada kWh exportado."""

    valle: float
    llano: float
    punta: float
    excedentes: float = 0.0


# Para comparar lo que se evita con lo que se carga cuando no se conocen los
# precios: unos corrientes de la 2.0TD (importa la proporción, no el valor).
PRECIOS_TIPICOS = Precios(valle=0.09, llano=0.12, punta=0.21, excedentes=0.04)


def ahorro_por_kwh(precios: Precios, bateria: Bateria, periodo: str) -> float:
    """€ que gana cada kWh que llega a la casa desde la batería cargada en
    Valle, si ese día hace falta en `periodo` (si no, se importaría)."""
    return getattr(precios, periodo) - precios.valle * bateria.kwh_red / bateria.kwh_casa


def perdida_por_kwh(precios: Precios, bateria: Bateria) -> float:
    """€ que pierde cada kWh cargado de más (medido como el que llegaría a la
    casa): la red se pagó y el sol que habría ocupado su sitio en la batería
    se exporta."""
    return (precios.valle * bateria.kwh_red - precios.excedentes * bateria.kwh_sol) / bateria.kwh_casa


def a_cubrir(precios: Precios | None, bateria: Bateria) -> tuple[str, ...]:
    """En qué periodos compensa cargar desde la red para no importar.

    Uno compensa si lo que se gana el día que la carga hace falta supera lo
    que se pierde el día que sobra (docs/DECISIONES.md §3). Sin precios, solo
    la Punta.
    """
    if precios is None:
        return (PUNTA,)
    perdida = max(perdida_por_kwh(precios, bateria), 0.0)
    return tuple(periodo for periodo in (LLANO, PUNTA) if ahorro_por_kwh(precios, bateria, periodo) > perdida)


def cuentas_precios(precios: Precios | None, bateria: Bateria) -> dict[str, float] | None:
    """Las cuentas de `a_cubrir`, en €/kWh, para los atributos."""
    if precios is None:
        return None
    return {
        "valle_en_casa": round(precios.valle * bateria.kwh_red / bateria.kwh_casa, 4),
        "ahorro_llano": round(ahorro_por_kwh(precios, bateria, LLANO), 4),
        "ahorro_punta": round(ahorro_por_kwh(precios, bateria, PUNTA), 4),
        "perdida_si_sobra": round(perdida_por_kwh(precios, bateria), 4),
    }


# ── El consumo de la casa ────────────────────────────────────────────


@dataclass
class Perfil:
    """El consumo de la casa hora a hora en un tipo de día (con periodos o de
    Valle entero), aprendido día a día.

    De cada hora guarda dos medias móviles: la del consumo y la de su
    variación (la varianza). La previsión es la media más `prudencia`
    desviaciones: la media sola se queda corta la mayoría de los días, y
    cuando se queda muy corta es cuando se importa en Punta
    (docs/DECISIONES.md §4).
    """

    media: list[float | None] = field(default_factory=lambda: [None] * 24)
    varianza: list[float] = field(default_factory=lambda: [0.0] * 24)
    dias: int = 0  # días aprendidos

    def aprende(self, dia: Sequence[float | None]) -> None:
        """Añade un día: los kWh de cada hora (None: hora sin medida, no
        cuenta)."""
        nuevo = False
        for hora, valor in enumerate(dia):
            if valor is None:
                continue
            nuevo = True
            media = self.media[hora]
            if media is None:
                self.media[hora] = valor
                continue
            diferencia = valor - media
            self.media[hora] = media + PESO * diferencia
            self.varianza[hora] = (1 - PESO) * (self.varianza[hora] + PESO * diferencia * diferencia)
        self.dias += nuevo

    def prevision(self, prudencia: float = 0.0) -> list[float]:
        """kWh previstos en cada hora: la media más `prudencia` desviaciones."""
        return [
            CONSUMO_INICIAL if media is None else media + prudencia * math.sqrt(varianza)
            for media, varianza in zip(self.media, self.varianza, strict=True)
        ]

    def a_dict(self) -> dict[str, Any]:
        return {"media": list(self.media), "varianza": list(self.varianza), "dias": self.dias}

    @classmethod
    def desde_dict(cls, datos: Any) -> Perfil:
        """Lo guardado en disco; lo que no cuadre se descarta entero."""
        perfil = cls()
        if not isinstance(datos, dict):
            return perfil
        media, varianza, dias = datos.get("media"), datos.get("varianza"), datos.get("dias")

        def numero(valor: Any) -> bool:
            return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)

        if (
            isinstance(media, list)
            and isinstance(varianza, list)
            and len(media) == len(varianza) == 24
            and all(v is None or (numero(v) and v >= 0) for v in media)
            and all(numero(v) and v >= 0 for v in varianza)
            and numero(dias)
        ):
            perfil.media = [None if v is None else float(v) for v in media]
            perfil.varianza = [float(v) for v in varianza]
            perfil.dias = int(dias)
        return perfil


# ── El modelo ────────────────────────────────────────────────────────


@dataclass
class Simulacion:
    soc: float  # al acabar
    importacion: dict[str, float]  # kWh de red en cada periodo (carga incluida)
    exportacion: float = 0.0
    carga_red: float = 0.0  # kWh de red que se fueron a la batería
    soc_min: float = 0.0
    soc_max: float = 0.0
    traza: list[float] = field(default_factory=list)  # SOC al acabar cada hora


def simula_dia(
    soc: float,
    consumo: Sequence[float],
    sol: Sequence[float],
    tramos: Sequence[Tramo],
    bateria: Bateria,
    *,
    desde: float = 0.0,
    hasta: int = 24,
    objetivo_carga: float | None = None,
    fin_carga: int = 8,
    potencia_red: float = 0.0,
) -> Simulacion:
    """El día hora a hora, desde `desde` (hora con fracción) hasta `hasta`.

    `consumo` y `sol`: kWh en cada hora del día (24 valores). Con
    `objetivo_carga`, en las horas de Valle antes de `fin_carga` se carga
    desde la red hasta ese SOC con la potencia que deje libre la casa de
    `potencia_red` (kW).
    """
    regimen = por_horas(tramos)
    r = Simulacion(soc=soc, importacion=dict.fromkeys(PERIODOS, 0.0), soc_min=soc, soc_max=soc)
    primera = int(desde)
    for hora in range(primera, hasta):
        parte = 1.0 - (desde - primera) if hora == primera else 1.0
        tramo = regimen[hora]
        neto = (sol[hora] - consumo[hora]) * parte
        carga = objetivo_carga is not None and tramo.periodo == VALLE and hora < fin_carga
        if neto >= 0:
            # El sol que sobra va a la batería; lo que no cabe, a la red.
            sube = min(neto / bateria.kwh_sol, 100.0 - soc)
            soc += sube
            r.exportacion += neto - sube * bateria.kwh_sol
        else:
            falta = -neto
            de_bateria = min(falta, max(0.0, soc - tramo.soc_minimo) * bateria.kwh_casa)
            soc -= de_bateria / bateria.kwh_casa
            if de_bateria < 1e-6 and not (carga and soc < objetivo_carga):
                soc -= bateria.drenaje * parte
            r.importacion[tramo.periodo] += falta - de_bateria
        if carga and soc < objetivo_carga:
            libre = max(0.0, potencia_red - max(consumo[hora] - sol[hora], 0.0)) * parte
            sube = min(libre / bateria.kwh_red, objetivo_carga - soc)
            soc += sube
            r.carga_red += sube * bateria.kwh_red
            r.importacion[VALLE] += sube * bateria.kwh_red
        soc = min(max(soc, 0.0), 100.0)
        r.soc_min = min(r.soc_min, soc)
        r.soc_max = max(r.soc_max, soc)
        r.traza.append(soc)
    r.soc = soc
    return r


def de_noche(consumo: Sequence[float], medio: Sequence[float] | None, fin_valle: int) -> list[float]:
    """El consumo con el que se mira cuánto cabe cargar: hasta el fin del Valle,
    el medio; después, el de siempre. La prudencia es para lo que hará falta de
    día; de noche hacía creer que casi no cabía carga."""
    return list(consumo) if medio is None else [*medio[:fin_valle], *consumo[fin_valle:]]


def objetivo(
    consumo: Sequence[float],
    sol: Sequence[float],
    tramos: Sequence[Tramo],
    bateria: Bateria,
    *,
    desde: float = 8,
    cubrir: Sequence[str] = (PUNTA,),
    tolerancia: float = TOLERANCIA,
    precios: Precios | None = None,
) -> tuple[int, float]:
    """El SOC más bajo (en puntos enteros) a la hora `desde` con el que la
    simulación no importa en los periodos de `cubrir`, y lo que aún
    importaría con él.

    Si no se consigue, o los últimos puntos apenas quitan importación, el que
    menos cuesta: lo que se importa en `cubrir`, más el sol que se exporta por
    no caber, más un poco por cada punto cargado (`ESFUERZO`). Con una
    tolerancia fija, unas migajas pedían 10 o 20 puntos más, y a veces por
    haber más sol.
    """
    precios = precios or PRECIOS_TIPICOS
    ahorro = {periodo: max(ahorro_por_kwh(precios, bateria, periodo), 0.0) for periodo in cubrir}
    esfuerzo = ESFUERZO * max(ahorro.values(), default=0.0)
    por_exportar = max(perdida_por_kwh(precios, bateria), 0.0) * bateria.kwh_casa / bateria.kwh_sol
    mejor: tuple[int, float] | None = None
    menor = math.inf
    for soc in range(101):
        simulado = simula_dia(float(soc), consumo, sol, tramos, bateria, desde=desde)
        queda = sum(simulado.importacion[periodo] for periodo in cubrir)
        coste = (
            sum(valor * simulado.importacion[periodo] for periodo, valor in ahorro.items())
            + por_exportar * simulado.exportacion
            + esfuerzo * bateria.kwh_casa * soc
        )
        if coste < menor - 1e-9:
            mejor, menor = (soc, queda), coste
        if queda <= tolerancia:
            break  # con más carga ya no se evita nada
    assert mejor is not None
    return mejor


@dataclass
class Plan:
    """Lo que pide una noche, con el sol ya rebajado por el margen."""

    necesario: int  # SOC al acabar el Valle con el que no se importa en lo cubierto
    meta: float  # el necesario, sin pasar del máximo del ayudante
    objetivo: float | None  # la meta si hay que cargar para llegar; si no, None
    soc_sin_cargar: float  # SOC previsto al acabar el Valle sin cargar
    soc_posible: float  # el más alto al que se llega cargando desde ahora
    energia: float  # kWh de red que pide la carga
    sin_carga: dict[str, float]  # importación prevista en el día sin cargar
    con_carga: dict[str, float]  # y cargando hasta el objetivo
    resto: float  # lo que se importaría en lo cubierto aun con el SOC necesario
    sol: float  # kWh de sol previstos desde el fin del Valle (con el margen)
    consumo: float  # kWh de consumo previstos desde el fin del Valle

    @property
    def alcanza(self) -> bool:
        """Da tiempo a cargar hasta el objetivo antes del fin del Valle."""
        return self.objetivo is None or self.soc_posible >= self.objetivo - 0.5

    def resumen(self) -> dict[str, Any]:
        return {
            "necesario": self.necesario,
            "meta": round(self.meta, 1),
            "objetivo": None if self.objetivo is None else round(self.objetivo, 1),
            "soc_sin_cargar": round(self.soc_sin_cargar, 1),
            "soc_posible": round(self.soc_posible, 1),
            "alcanza": self.alcanza,
            "energia_kwh": round(self.energia, 2),
            "sin_carga": {p: round(v, 2) for p, v in self.sin_carga.items() if p != VALLE},
            "con_carga": {p: round(v, 2) for p, v in self.con_carga.items() if p != VALLE},
            "inevitable_kwh": round(self.resto, 2),
            "sol_kwh": round(self.sol, 1),
            "consumo_kwh": round(self.consumo, 1),
        }


def planear(
    soc: float,
    consumo: Sequence[float],
    sol: Sequence[float],
    tramos: Sequence[Tramo],
    bateria: Bateria,
    *,
    potencia_red: float,
    desde: float = 0.0,
    fin_valle: int = 8,
    margen_prevision: float = 15.0,
    soc_maximo: float = 100.0,
    cubrir: Sequence[str] = (PUNTA,),
    precios: Precios | None = None,
    consumo_medio: Sequence[float] | None = None,
) -> Plan:
    """La carga de una madrugada: `soc` es el de ahora (hora `desde`), y
    `consumo` y `sol`, los previstos para el día que empieza. `consumo_medio`
    es el consumo sin la prudencia: con él se mira lo que cabe cargar."""
    cargando_consumo = de_noche(consumo, consumo_medio, fin_valle)
    prudente = [valor * (1 - margen_prevision / 100) for valor in sol]
    sin = simula_dia(soc, consumo, prudente, tramos, bateria, desde=desde)
    if desde < fin_valle:
        soc_fin_valle = simula_dia(soc, consumo, prudente, tramos, bateria, desde=desde, hasta=fin_valle).soc
    else:
        soc_fin_valle = soc
    necesario, resto = objetivo(consumo, prudente, tramos, bateria, desde=fin_valle, cubrir=cubrir, precios=precios)
    meta = min(float(necesario), soc_maximo)
    carga = meta if meta > soc_fin_valle else None
    cargando = dict(fin_carga=fin_valle, potencia_red=potencia_red)
    posible = soc_fin_valle
    if desde < fin_valle:
        posible = simula_dia(
            soc, cargando_consumo, prudente, tramos, bateria,
            desde=desde, hasta=fin_valle, objetivo_carga=soc_maximo, **cargando,
        ).soc
    con = sin
    if carga is not None and desde < fin_valle:
        con = simula_dia(soc, cargando_consumo, prudente, tramos, bateria, desde=desde, objetivo_carga=carga, **cargando)
    return Plan(
        necesario=necesario,
        meta=meta,
        objetivo=carga,
        soc_sin_cargar=soc_fin_valle,
        soc_posible=posible,
        energia=con.carga_red,
        sin_carga=sin.importacion,
        con_carga=con.importacion,
        resto=resto,
        sol=sum(prudente[fin_valle:]),
        consumo=sum(consumo[fin_valle:]),
    )


# ── La decisión en cada momento ──────────────────────────────────────


@dataclass
class Ajustes:
    bateria: Bateria
    potencia_red: float  # kW que se pueden importar como mucho
    margen_prevision: float = 15.0  # % que se le quita al sol previsto
    hora_decision: time = time(0, 5)
    fin_valle: int = 8
    soc_maximo: float = 100.0  # lo más que deja mandar el ayudante
    # Días sin llenarse a partir de los cuales se pide una carga de corrección.
    dias_correccion: float = 3.0
    # En la carga de corrección, cargar desde la red solo lo justo para que el
    # sol la termine de llenar (si el sol puede); si no, llenarla desde la red.
    sol_termina: bool = True


@dataclass
class Lectura:
    """Las entradas en un momento. `ahora` es hora local con zona."""

    ahora: datetime
    # Tramos del inversor en un día con periodos.
    tramos: tuple[Tramo, ...]
    soc: float | None = None
    # ¿Hoy / mañana son días con periodos? False: Valle las 24 h; None: no se sabe.
    con_periodos_hoy: bool | None = None
    con_periodos_manana: bool | None = None
    # Sol previsto: kWh en cada hora del día (24 valores) o None.
    sol_hoy: list[float] | None = None
    sol_manana: list[float] | None = None
    # Consumo previsto (kWh en cada hora, ya con la prudencia: `Perfil`) de un
    # día con periodos y de uno de Valle entero.
    consumo: list[float] = field(default_factory=lambda: [CONSUMO_INICIAL] * 24)
    consumo_valle: list[float] = field(default_factory=lambda: [CONSUMO_INICIAL] * 24)
    # Los mismos sin la prudencia (None: se usan los de arriba).
    consumo_medio: list[float] | None = None
    consumo_valle_medio: list[float] | None = None
    # SOC mínimo del inversor en un día de Valle entero.
    soc_minimo_valle: float = 100.0
    # Precios de la tarifa; sin ellos se cubre solo la Punta.
    precios: Precios | None = None
    # Puntos que el SOC leído marca de más (la deriva del BMS desde la última
    # carga completa) y días desde esa carga (None: no se sabe).
    deriva: float = 0.0
    dias_sin_llenar: float | None = None
    # Lo que gasta ahora la casa (kW, media de los últimos minutos; None: no
    # se sabe): de noche, lo que deja libre de `potencia_red` es lo que puede
    # cargar la batería.
    consumo_ahora: float | None = None


@dataclass
class Memoria:
    """Lo que dura más que una llamada. Se guarda en disco."""

    # Día (ISO) cuya madrugada se está decidiendo.
    noche: str | None = None
    # Se está mandando cargar, y hasta qué SOC.
    cargando: bool = False
    consigna: int | None = None
    # Hora (ISO) a la que la carga de esta noche llegó a su consigna.
    alcanzada: str | None = None
    # Hora (ISO) a la que empezó la carga de corrección de esta noche: sigue
    # hasta que la batería se llene, aunque al subir el SOC el sol ya bastara.
    correccion: str | None = None
    # Consigna (escala del BMS) de la carga de corrección con el sol de esta
    # noche, y hora (ISO) del último intento con el sol: si desde entonces no
    # se ha llenado, la siguiente se llena desde la red. Esta no se borra
    # cada noche.
    sol_consigna: int | None = None
    intento_sol: str | None = None

    def a_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def desde_dict(cls, datos: dict[str, Any] | None) -> Memoria:
        memoria = cls()
        for clave, valor in (datos or {}).items():
            if clave == "cargando" and isinstance(valor, bool):
                memoria.cargando = valor
            elif clave in ("consigna", "sol_consigna") and isinstance(valor, int) and not isinstance(valor, bool):
                setattr(memoria, clave, valor)
            elif clave in ("noche", "alcanzada", "correccion", "intento_sol") and isinstance(valor, str):
                setattr(memoria, clave, valor)
        return memoria


@dataclass
class Decision:
    estado: str
    cargar: bool  # lo que manda (o mandaría): cargar desde la red
    motivo: str
    consigna: int | None = None  # hasta qué SOC cargar
    datos: dict[str, Any] = field(default_factory=dict)
    # La carga es (o será esta noche) para llenar la batería: la casa no debe
    # cortarla por SOC, sino al llenarse.
    correccion: bool = False


def _pct(valor: float) -> str:
    return f"{valor:.0f} %"


def _kwh(valor: float) -> str:
    """«3,2 kWh», con coma decimal."""
    return f"{valor:.1f} kWh".replace(".", ",")


def _kw(valor: float) -> str:
    """«4,5 kW», con coma decimal."""
    return f"{valor:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " kW"


_NOMBRES = {LLANO: "Llano", PUNTA: "Punta"}


def _en(cubrir: Sequence[str]) -> str:
    """«en Punta» o «en Llano ni en Punta», tras «no importar»."""
    return "en " + " ni en ".join(_NOMBRES[p] for p in cubrir)


def _cuentas(plan: Plan, cubrir: Sequence[str]) -> str:
    """De dónde sale el SOC necesario, para el final del motivo."""
    texto = f"{_kwh(plan.sol)} de sol previsto para {_kwh(plan.consumo)} de consumo"
    if plan.resto > TOLERANCIA:
        donde = " y ".join(_NOMBRES[p] for p in cubrir)
        texto += f"; ni así se evita del todo: quedarían {_kwh(plan.resto)} en {donde}"
    return texto


def _euros(valor: float) -> str:
    """«0,093 €/kWh», con coma decimal."""
    return f"{valor:.3f} €/kWh".replace(".", ",")


def _no_compensa(precios: Precios, bateria: Bateria) -> str:
    en_casa = precios.valle * bateria.kwh_red / bateria.kwh_casa
    return (
        f"Con estos precios no compensa cargar desde la red: un kWh de Valle llega a la casa a "
        f"{_euros(en_casa)}, y lo ahorrado en Llano ({_euros(precios.llano)}) o Punta "
        f"({_euros(precios.punta)}) no cubre lo que se pierde los días que sobra"
    )


def _bastan(plan: Plan) -> str:
    """«bastan 30 %», o que con el sol previsto no hace falta batería."""
    return f"bastan {_pct(plan.meta)}" if plan.meta >= 1 else "el sol previsto basta"


def decidir(lectura: Lectura, ajustes: Ajustes, memoria: Memoria) -> Decision:
    ahora = lectura.ahora
    hora = ahora.hour + ahora.minute / 60 + ahora.second / 3600
    fin = ajustes.fin_valle
    a_las = f"a las {fin:02d}:00"
    decide = ajustes.hora_decision.hour + ajustes.hora_decision.minute / 60
    cubrir = a_cubrir(lectura.precios, ajustes.bateria)
    en = _en(cubrir) if cubrir else ""
    # La escala real: lo leído menos lo que el BMS marca de más.
    leido = lectura.soc
    soc_real = None if leido is None else max(leido - max(lectura.deriva, 0.0), 0.0)
    deriva = 0.0 if leido is None or soc_real is None else leido - soc_real
    tramos = tramos_reales(lectura.tramos, max(lectura.deriva, 0.0))
    minimo_valle = tramos_reales(dia_de_valle(lectura.soc_minimo_valle), max(lectura.deriva, 0.0))
    datos: dict[str, Any] = {
        "cubre": list(cubrir),
        "precios": cuentas_precios(lectura.precios, ajustes.bateria),
        "soc_estimado": None if soc_real is None else round(soc_real, 1),
        "deriva": round(lectura.deriva, 1),
        "dias_sin_llenar": None if lectura.dias_sin_llenar is None else round(lectura.dias_sin_llenar, 2),
        "correccion": False,
        "correccion_sol": None,
    }
    # Cuándo se llenó por última vez (None: no se sabe).
    llena: datetime | None = None
    if lectura.dias_sin_llenar is not None:
        llena = ahora - timedelta(days=max(lectura.dias_sin_llenar, 0.0))

    def resultado(
        estado: str,
        cargar: bool,
        motivo: str,
        consigna: int | None = None,
        *,
        correccion: bool = False,
        por_plan: bool = False,
    ) -> Decision:
        # `por_plan`: hay que llenarla porque lo pide el plan de esta noche, no
        # porque toque por días. La casa tampoco debe cortarla por SOC, pero no
        # queda apuntada: se vuelve a echar cuentas cada minuto.
        if cargar:
            memoria.consigna, memoria.alcanzada = consigna, None
            if correccion and not por_plan and memoria.correccion is None:
                memoria.correccion = ahora.isoformat()
        elif memoria.cargando and estado == CARGADA:
            memoria.alcanzada = ahora.isoformat()
        memoria.cargando = cargar
        datos["correccion"] = correccion
        return Decision(estado, cargar, motivo, consigna, datos, correccion)

    def del_dia(con_periodos: bool | None) -> tuple[tuple[Tramo, ...], list[float]]:
        """Tramos (en la escala real) y consumo de un día."""
        if con_periodos is False:
            return minimo_valle, lectura.consumo_valle
        return tramos, lectura.consumo

    def cargando_en(dia: tuple[tuple[Tramo, ...], list[float]]) -> list[float]:
        """El consumo de ese día para ver lo que cabe cargar de noche."""
        medio = lectura.consumo_valle_medio if dia[1] is lectura.consumo_valle else lectura.consumo_medio
        return de_noche(dia[1], medio, fin)

    def toca_llenar(
        dias_al_acabar: float,
        soc: float | None,
        sol: list[float] | None,
        dia: tuple[tuple[Tramo, ...], list[float]],
        desde: float,
    ) -> bool:
        """Si el día acabará con demasiados días sin llenarse y el sol (con el
        margen) no la va a llenar desde `soc` a la hora `desde`."""
        if lectura.dias_sin_llenar is None or dias_al_acabar < ajustes.dias_correccion:
            return False
        if soc is None or sol is None:
            return True  # sin saberlo, mejor llenarla
        tramos_dia, consumo_dia = dia
        prudente = [v * (1 - ajustes.margen_prevision / 100) for v in sol]
        return simula_dia(soc, consumo_dia, prudente, tramos_dia, ajustes.bateria, desde=desde).soc_max < LLENA

    def con_sol(
        dias_al_acabar: float,
        soc: float | None,
        sol: list[float] | None,
        dia: tuple[tuple[Tramo, ...], list[float]],
        desde: float,
    ) -> float | None:
        """La carga de corrección con el sol: el SOC real hasta el que cargar
        en el Valle para que el sol (con el margen) la termine de llenar, más
        `MARGEN_SOL`. None si hay que llenarla desde la red: está apagado, el
        sol no llega, ya se probó y no se llenó, o pasan demasiados días."""
        if not ajustes.sol_termina or soc is None or sol is None:
            return None
        if dias_al_acabar >= ajustes.dias_correccion + DIAS_TOPE_SOL:
            return None
        if memoria.intento_sol is not None and (llena is None or llena < datetime.fromisoformat(memoria.intento_sol)):
            return None  # el último intento no la llenó
        tramos_dia, consumo_dia = dia[0], cargando_en(dia)
        prudente = [v * (1 - ajustes.margen_prevision / 100) for v in sol]

        def llega(hasta: float) -> bool:
            sim = simula_dia(
                soc, consumo_dia, prudente, tramos_dia, ajustes.bateria, desde=desde,
                objetivo_carga=hasta, fin_carga=fin, potencia_red=ajustes.potencia_red,
            )
            return sim.soc_max >= LLENA

        tope = LLENA - MARGEN_SOL
        if not llega(tope):
            return None
        bajo, alto = math.floor(soc), math.ceil(tope)
        while bajo < alto:  # el menor SOC entero con el que el sol la llena
            medio = (bajo + alto) // 2
            if llega(medio):
                alto = medio
            else:
                bajo = medio + 1
        return bajo + MARGEN_SOL

    def espera_al_sol(dias_al_acabar: float, soc: float | None, desde: float) -> bool:
        """Hoy y mañana son de Valle entero: si el sol de mañana (con el margen)
        la llena partiendo de cómo acabe hoy sin cargar, la carga de corrección
        de hoy desde la red sobra. Apunta el intento: si no se llena, la
        siguiente no espera al sol (como `con_sol`)."""
        if not ajustes.sol_termina or lectura.con_periodos_manana is not False:
            return False
        if soc is None or lectura.sol_hoy is None or lectura.sol_manana is None:
            return False
        if dias_al_acabar + 1 >= ajustes.dias_correccion + DIAS_TOPE_SOL:
            return False
        if memoria.intento_sol is not None:
            intento = datetime.fromisoformat(memoria.intento_sol)
            if intento.date() != ahora.date() and (llena is None or llena < intento):
                return False  # el último intento con el sol no la llenó (el de hoy sigue en pie)
        tramos_dia, consumo_dia = del_dia(False)
        margen = 1 - ajustes.margen_prevision / 100
        hoy_sim = simula_dia(soc, consumo_dia, [v * margen for v in lectura.sol_hoy], tramos_dia, ajustes.bateria,
                             desde=desde)
        manana = simula_dia(hoy_sim.soc, consumo_dia, [v * margen for v in lectura.sol_manana], tramos_dia,
                            ajustes.bateria)
        if manana.soc_max < LLENA:
            return False
        if memoria.intento_sol is None:
            memoria.intento_sol = ahora.isoformat()
        datos["espera_sol"] = True
        return True

    def esperando_al_sol() -> Decision:
        return resultado(
            DIA_VALLE, False,
            f"Toca carga de corrección ({sin_llenar()}), pero hoy y mañana son Valle todo el día y el sol de "
            f"mañana la llenará: hoy no se carga desde la red.",
        )

    def sin_llenar() -> str:
        """«4 días sin llenarse»."""
        if lectura.dias_sin_llenar is None:
            return "sin saber cuándo se llenó por última vez"
        dias = round(lectura.dias_sin_llenar)
        return f"{dias} {'día' if dias == 1 else 'días'} sin llenarse"

    def en_bms(consigna: int) -> str:
        """«del BMS (unos 72 % reales)» cuando hay deriva."""
        if deriva < 0.5:
            return ""
        return f" del BMS (unos {_pct(consigna - deriva)} reales; marca {deriva:.0f} puntos de más)"

    def plan_de(soc: float, sol: list[float], desde: float) -> Plan:
        return planear(
            soc,
            lectura.consumo,
            sol,
            tramos,
            ajustes.bateria,
            potencia_red=ajustes.potencia_red,
            desde=desde,
            fin_valle=fin,
            margen_prevision=ajustes.margen_prevision,
            soc_maximo=ajustes.soc_maximo,
            cubrir=cubrir,
            precios=lectura.precios,
            consumo_medio=lectura.consumo_medio,
        )

    def publica_plan() -> None:
        """Las cuentas de esta noche también con una carga de corrección en
        marcha, con los kWh que pide llenarla."""
        if lectura.con_periodos_hoy is not True or not cubrir or soc_real is None or lectura.sol_hoy is None:
            return
        datos.update(plan_de(soc_real, lectura.sol_hoy, hora).resumen())
        datos["energia_kwh"] = round((100.0 - soc_real) * ajustes.bateria.kwh_red, 2)

    def al_paso(consigna: int | None = None) -> str:
        """Con la carga en marcha, si con lo que gasta ahora la casa no da
        tiempo a llegar a la `consigna` (escala del BMS) o, sin ella, a
        llenarla antes del fin del Valle: lo dice (con estufas encendidas, a
        la batería le puede quedar muy poco; docs/DECISIONES.md §9)."""
        if lectura.consumo_ahora is None or soc_real is None or ajustes.potencia_red <= 0 or hora >= fin:
            return ""  # de día (en un día de Valle entero) el sol también carga: no se predice
        libre = max(0.0, ajustes.potencia_red - lectura.consumo_ahora)
        real = min(soc_real + libre * max(fin - hora, 0.0) / ajustes.bateria.kwh_red, 100.0)
        datos["libre_kw"] = round(libre, 2)
        datos["al_paso"] = round(min(real + deriva, 100.0), 1)
        # Corto: el sensor del motivo se queda con 255 caracteres.
        gasta = f"La casa gasta {_kw(lectura.consumo_ahora)} de {_kw(ajustes.potencia_red)}"
        if consigna is None:
            if real >= LLENA:
                return ""
            return f" {gasta}: no se llenará esta noche (unos {_pct(real)} reales {a_las})."
        if real + deriva >= consigna - 1:
            return ""
        return f" {gasta}: a este paso llegará hasta unos {_pct(real + deriva)} {a_las}."

    def cabe_llenarla(soc: float | None, sol: list[float] | None, desde: float) -> str:
        """De día: si con el consumo previsto no cabe llenarla esta noche."""
        if soc is None or ajustes.potencia_red <= 0:
            return ""
        dia = del_dia(lectura.con_periodos_manana)
        tramos_dia, consumo_dia = dia[0], cargando_en(dia)
        prudente = [v * (1 - ajustes.margen_prevision / 100) for v in (sol or [0.0] * 24)]
        posible = simula_dia(
            soc, consumo_dia, prudente, tramos_dia, ajustes.bateria, desde=desde, hasta=fin,
            objetivo_carga=100.0, fin_carga=fin, potencia_red=ajustes.potencia_red,
        ).soc
        if posible >= LLENA:
            return ""
        return f" Con el consumo previsto solo cabe hasta unos {_pct(posible)} reales: puede que no se llene."

    def consigna_normal() -> int | None:
        """La consigna (escala del BMS) de una noche normal, si se puede
        calcular: la de corrección con el sol no baja de ella."""
        if lectura.con_periodos_hoy is not True or not cubrir or soc_real is None or lectura.sol_hoy is None:
            return None
        normal = plan_de(soc_real, lectura.sol_hoy, hora)
        if normal.objetivo is None:
            return None
        exacta = normal.meta + soc_real - normal.soc_sin_cargar + deriva
        return min(math.ceil(exacta), math.floor(ajustes.soc_maximo))

    if hora >= fin and lectura.con_periodos_hoy is False:
        # ── Día de Valle entero: la carga de corrección sigue (o empieza) de
        # día, al precio de Valle, hasta llenarla. Por la noche la casa puede
        # dejarle muy poco sitio (estufas); de día ayuda el sol (§9). ──
        hoy = ahora.date().isoformat()
        if memoria.noche != hoy:
            memoria.noche, memoria.cargando, memoria.consigna, memoria.alcanzada = hoy, False, None, None
            memoria.correccion = memoria.sol_consigna = None
        tope = math.floor(ajustes.soc_maximo)
        if memoria.correccion is not None:
            empezada = datetime.fromisoformat(memoria.correccion)
            if llena is None or llena < empezada:
                motivo = (
                    f"Carga de corrección, empezada a las {empezada:%H:%M} con {sin_llenar()}: hoy es Valle todo "
                    f"el día y sigue de día hasta llenarla, sin cortar por SOC, para que el BMS corrija su SOC."
                )
                return resultado(CARGANDO, True, motivo, tope, correccion=True)
        else:
            dias_al_acabar = max(lectura.dias_sin_llenar or 0.0, 0.0) + (24 - hora) / 24
            if toca_llenar(dias_al_acabar, soc_real, lectura.sol_hoy, del_dia(False), hora):
                if espera_al_sol(dias_al_acabar, soc_real, hora):
                    return esperando_al_sol()
                motivo = (
                    f"Carga de corrección: {sin_llenar()}, hoy es Valle todo el día y el sol que queda no la "
                    f"llenará. Se carga desde la red hasta llenarla, sin cortar por SOC, para que el BMS "
                    f"corrija su SOC."
                )
                return resultado(CARGANDO, True, motivo, tope, correccion=True)
        # Si no, como cualquier día: lo que hará esta noche.

    if hora < fin:
        # ── La madrugada de hoy: se decide y, si hace falta, se carga ──
        hoy = ahora.date().isoformat()
        if memoria.noche != hoy:
            memoria.noche, memoria.cargando, memoria.consigna, memoria.alcanzada = hoy, False, None, None
            memoria.correccion = memoria.sol_consigna = None
        if memoria.intento_sol is not None and llena is not None and llena >= datetime.fromisoformat(
            memoria.intento_sol
        ):
            memoria.intento_sol = None  # el sol la llenó
        if memoria.sol_consigna is not None:
            # La carga de corrección con el sol empezada: hasta su consigna, y
            # esa noche ya no se vuelve a cargar.
            consigna = memoria.sol_consigna
            datos["correccion_sol"] = consigna
            if memoria.cargando and (leido is None or leido < consigna):
                motivo = (
                    f"Carga de corrección con el sol: se carga desde la red hasta el {consigna} %{en_bms(consigna)} "
                    f"y el sol de hoy la terminará de llenar para que el BMS corrija su SOC."
                )
                return resultado(CARGANDO, True, motivo + al_paso(consigna), consigna)
            cuando = datetime.fromisoformat(memoria.alcanzada) if memoria.alcanzada else ahora
            return resultado(
                CARGADA, False, f"Cargada a las {cuando:%H:%M} hasta el {consigna} %: el sol de hoy la terminará "
                f"de llenar (carga de corrección con el sol).", consigna,
            )
        if memoria.correccion is not None:
            # Una carga de corrección empezada sigue hasta que se llene: al
            # subir el SOC el sol de hoy acabaría bastando, y la casa cortaría
            # por SOC con el BMS marcando de más (§9).
            empezada = datetime.fromisoformat(memoria.correccion)
            if llena is None or llena < empezada:
                publica_plan()
                motivo = (
                    f"Carga de corrección, empezada a las {empezada:%H:%M} con {sin_llenar()}: se carga desde "
                    f"la red hasta llenarla, sin cortar por SOC, para que el BMS corrija su SOC."
                )
                motivo += al_paso()
                return resultado(CARGANDO, True, motivo, math.floor(ajustes.soc_maximo), correccion=True)
            if memoria.cargando:
                memoria.alcanzada = llena.isoformat()
            memoria.cargando = False
            datos["correccion"] = False
            return Decision(
                CARGADA, False, f"Llena a las {llena:%H:%M}: carga de corrección hecha.", None, datos, False
            )
        dias_al_acabar = max(lectura.dias_sin_llenar or 0.0, 0.0) + (24 - hora) / 24
        if toca_llenar(dias_al_acabar, soc_real, lectura.sol_hoy, del_dia(lectura.con_periodos_hoy), hora):
            if lectura.con_periodos_hoy is False and espera_al_sol(dias_al_acabar, soc_real, hora):
                return esperando_al_sol()
            tope = math.floor(ajustes.soc_maximo)
            hasta = con_sol(dias_al_acabar, soc_real, lectura.sol_hoy, del_dia(lectura.con_periodos_hoy), hora)
            consigna = None if hasta is None else max(math.ceil(hasta + deriva), consigna_normal() or 0)
            if consigna is not None and consigna >= tope:
                consigna = None  # tanto como llenarla: desde la red
            if hora < decide:
                cual = "carga de corrección con el sol" if consigna is not None else "carga de corrección"
                return resultado(ESPERANDO, False, f"Se decide a las {ajustes.hora_decision:%H:%M}: toca {cual}.")
            if consigna is not None:
                memoria.sol_consigna, memoria.intento_sol = consigna, ahora.isoformat()
                datos["correccion_sol"] = consigna
                motivo = (
                    f"Carga de corrección con el sol: {sin_llenar()}. Se carga desde la red hasta el {consigna} %"
                    f"{en_bms(consigna)} y el sol de hoy la terminará de llenar para que el BMS corrija su SOC."
                )
                return resultado(CARGANDO, True, motivo + al_paso(consigna), consigna)
            publica_plan()
            motivo = (
                f"Carga de corrección: {sin_llenar()} y el sol de hoy no la llenará. Se carga desde la red "
                f"hasta llenarla, sin cortar por SOC, para que el BMS corrija su SOC."
            )
            return resultado(CARGANDO, True, motivo + al_paso(), tope, correccion=True)
        if lectura.con_periodos_hoy is False:
            return resultado(DIA_VALLE, False, "Hoy es Valle todo el día: no se carga desde la red.")
        falta = None
        if lectura.con_periodos_hoy is None:
            falta = "No se sabe si hoy es día con periodos"
        elif lectura.soc is None:
            falta = "Falta el SOC de la batería"
        elif lectura.sol_hoy is None:
            falta = "Falta la previsión solar de hoy"
        if falta:
            # Un hueco en los datos no corta una carga empezada: la para su
            # automatización al llegar a la consigna o al acabar el Valle.
            if memoria.cargando:
                return resultado(SIN_DATOS, True, f"{falta}: sigue la carga en marcha.", memoria.consigna)
            return resultado(SIN_DATOS, False, f"{falta}: no se carga.")
        if not cubrir:
            assert lectura.precios is not None
            return resultado(NO_HACE_FALTA, False, _no_compensa(lectura.precios, ajustes.bateria) + ".")
        assert leido is not None and soc_real is not None and lectura.sol_hoy is not None
        plan = plan_de(soc_real, lectura.sol_hoy, hora)
        datos.update(plan.resumen())
        # Lo necesario al fin del Valle más lo que la batería perderá (parada)
        # o ganará (con el sol de primera hora) hasta entonces, pasado a la
        # escala del BMS: con ella corta la casa.
        exacta = plan.meta + soc_real - plan.soc_sin_cargar + deriva
        # Si con lo que marca de más no cabe en el ayudante, hay que llenarla
        # (y que la casa no la corte por SOC, que llega al 100 % antes).
        llenar = deriva >= 0.5 and exacta > ajustes.soc_maximo
        exacta = min(exacta, ajustes.soc_maximo)
        consigna = min(math.ceil(exacta), math.floor(ajustes.soc_maximo))
        datos["consigna"] = consigna
        if hora < decide:
            return resultado(ESPERANDO, False, f"Se decide a las {ajustes.hora_decision:%H:%M}.")
        hace_falta = f"{a_las} hacen falta {_pct(plan.meta)} para no importar {en} ({_cuentas(plan, cubrir)})"
        cargar = llenar or leido < (exacta if memoria.cargando else exacta - HISTERESIS)
        if cargar:
            if llenar:
                motivo = (
                    f"Cargando desde la red hasta llenarla: {hace_falta}, y el BMS marca {deriva:.0f} puntos "
                    f"de más ({sin_llenar()})."
                )
            else:
                motivo = f"Cargando desde la red hasta el {consigna} %{en_bms(consigna)}: {hace_falta}."
            if not plan.alcanza:
                motivo += f" Esta noche solo cabe hasta el {_pct(plan.soc_posible)}."
            motivo += al_paso(None if llenar else consigna)
            return resultado(CARGANDO, True, motivo, consigna, correccion=llenar, por_plan=True)
        if memoria.cargando or memoria.alcanzada is not None:
            cuando = datetime.fromisoformat(memoria.alcanzada) if memoria.alcanzada else ahora
            return resultado(CARGADA, False, f"Cargada a las {cuando:%H:%M}: {hace_falta}.")
        return resultado(
            NO_HACE_FALTA,
            False,
            f"No hace falta cargar: {a_las} habrá {_pct(plan.soc_sin_cargar)} y {_bastan(plan)} "
            f"para no importar {en} ({_cuentas(plan, cubrir)}).",
        )

    # ── De día: lo que hará esta noche, con lo que se sabe ahora ──
    # El SOC con el que se llegará a la madrugada: lo que queda de hoy.
    soc_noche: float | None = None
    if soc_real is not None:
        tramos_hoy, consumo_hoy = del_dia(lectura.con_periodos_hoy)
        sol_hoy = [v * (1 - ajustes.margen_prevision / 100) for v in (lectura.sol_hoy or [0.0] * 24)]
        soc_noche = simula_dia(soc_real, consumo_hoy, sol_hoy, tramos_hoy, ajustes.bateria, desde=hora).soc
        datos["soc_medianoche"] = round(soc_noche, 1)
    dias_manana = max(lectura.dias_sin_llenar or 0.0, 0.0) + (24 - hora) / 24 + 1
    if toca_llenar(dias_manana, soc_noche, lectura.sol_manana, del_dia(lectura.con_periodos_manana), decide):
        hasta = con_sol(dias_manana, soc_noche, lectura.sol_manana, del_dia(lectura.con_periodos_manana), decide)
        if hasta is not None and hasta < math.floor(ajustes.soc_maximo):
            datos["correccion_sol"] = math.ceil(hasta)
            motivo = (
                f"Esta noche tocará carga de corrección con el sol: {sin_llenar()}. Se cargará desde la red "
                f"hasta unos {_pct(hasta)} reales y el sol de mañana la terminará de llenar para que el BMS "
                f"corrija su SOC."
            )
            return resultado(CARGARA, False, motivo)
        motivo = (
            f"Esta noche tocará carga de corrección: {sin_llenar()} y el sol de mañana no la llenará. "
            f"Se cargará desde la red hasta llenarla para que el BMS corrija su SOC."
        )
        motivo += cabe_llenarla(soc_noche, lectura.sol_manana, decide)
        return resultado(CARGARA, False, motivo, correccion=True)
    if lectura.con_periodos_manana is False:
        return resultado(DIA_VALLE, False, "Mañana es Valle todo el día: esta noche no se cargará.")
    if not cubrir:
        assert lectura.precios is not None
        motivo = _no_compensa(lectura.precios, ajustes.bateria) + ": esta noche no se cargará."
        return resultado(NO_HACE_FALTA, False, motivo)
    falta_dia = []
    if lectura.con_periodos_manana is None:
        falta_dia.append("si mañana es día con periodos")
    if lectura.soc is None:
        falta_dia.append("el SOC de la batería")
    if lectura.sol_manana is None:
        falta_dia.append("la previsión solar de mañana")
    if falta_dia:
        return resultado(
            ESPERANDO,
            False,
            f"Se decide a las {ajustes.hora_decision:%H:%M}; ahora falta {' y '.join(falta_dia)}.",
        )
    assert soc_noche is not None and lectura.sol_manana is not None
    plan = plan_de(soc_noche, lectura.sol_manana, decide)
    datos.update(plan.resumen())
    if plan.objetivo is not None:
        motivo = (
            f"Esta noche cargará: mañana {a_las} harán falta {_pct(plan.meta)} para no importar {en} "
            f"y se llegará a medianoche con unos {_pct(soc_noche)} ({_cuentas(plan, cubrir)})."
        )
        if not plan.alcanza:
            motivo += f" Solo cabe hasta el {_pct(plan.soc_posible)}."
        return resultado(CARGARA, False, motivo)
    return resultado(
        NO_HACE_FALTA,
        False,
        f"Esta noche no hará falta cargar: mañana {a_las} habrá unos {_pct(plan.soc_sin_cargar)} y "
        f"{_bastan(plan)} ({_cuentas(plan, cubrir)}).",
    )
