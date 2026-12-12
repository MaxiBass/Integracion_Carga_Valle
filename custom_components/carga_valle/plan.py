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
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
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


def objetivo(
    consumo: Sequence[float],
    sol: Sequence[float],
    tramos: Sequence[Tramo],
    bateria: Bateria,
    *,
    desde: float = 8,
    cubrir: Sequence[str] = (PUNTA,),
    tolerancia: float = TOLERANCIA,
) -> tuple[int, float]:
    """El SOC más bajo (en puntos enteros) a la hora `desde` con el que la
    simulación no importa en los periodos de `cubrir`, y lo que aún
    importaría con él.

    Si ni con el 100 % se consigue, el más bajo a partir del cual cargar más
    ya no mejora (en más de la tolerancia).
    """
    mejor: tuple[int, float] | None = None
    for soc in range(101):
        simulado = simula_dia(float(soc), consumo, sol, tramos, bateria, desde=desde)
        queda = sum(simulado.importacion[periodo] for periodo in cubrir)
        if queda <= tolerancia:
            return soc, queda
        if mejor is None or queda < mejor[1] - tolerancia:
            mejor = (soc, queda)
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
) -> Plan:
    """La carga de una madrugada: `soc` es el de ahora (hora `desde`), y
    `consumo` y `sol`, los previstos para el día que empieza."""
    prudente = [valor * (1 - margen_prevision / 100) for valor in sol]
    sin = simula_dia(soc, consumo, prudente, tramos, bateria, desde=desde)
    if desde < fin_valle:
        soc_fin_valle = simula_dia(soc, consumo, prudente, tramos, bateria, desde=desde, hasta=fin_valle).soc
    else:
        soc_fin_valle = soc
    necesario, resto = objetivo(consumo, prudente, tramos, bateria, desde=fin_valle, cubrir=cubrir)
    meta = min(float(necesario), soc_maximo)
    carga = meta if meta > soc_fin_valle else None
    cargando = dict(fin_carga=fin_valle, potencia_red=potencia_red)
    posible = soc_fin_valle
    if desde < fin_valle:
        posible = simula_dia(
            soc, consumo, prudente, tramos, bateria, desde=desde, hasta=fin_valle, objetivo_carga=soc_maximo, **cargando
        ).soc
    con = sin
    if carga is not None and desde < fin_valle:
        con = simula_dia(soc, consumo, prudente, tramos, bateria, desde=desde, objetivo_carga=carga, **cargando)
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
    # SOC mínimo del inversor en un día de Valle entero.
    soc_minimo_valle: float = 100.0
    # Precios de la tarifa; sin ellos se cubre solo la Punta.
    precios: Precios | None = None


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

    def a_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def desde_dict(cls, datos: dict[str, Any] | None) -> Memoria:
        memoria = cls()
        for clave, valor in (datos or {}).items():
            if clave == "cargando" and isinstance(valor, bool):
                memoria.cargando = valor
            elif clave == "consigna" and isinstance(valor, int) and not isinstance(valor, bool):
                memoria.consigna = valor
            elif clave in ("noche", "alcanzada") and isinstance(valor, str):
                setattr(memoria, clave, valor)
        return memoria


@dataclass
class Decision:
    estado: str
    cargar: bool  # lo que manda (o mandaría): cargar desde la red
    motivo: str
    consigna: int | None = None  # hasta qué SOC cargar
    datos: dict[str, Any] = field(default_factory=dict)


def _pct(valor: float) -> str:
    return f"{valor:.0f} %"


def _kwh(valor: float) -> str:
    """«3,2 kWh», con coma decimal."""
    return f"{valor:.1f} kWh".replace(".", ",")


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
    datos: dict[str, Any] = {
        "cubre": list(cubrir),
        "precios": cuentas_precios(lectura.precios, ajustes.bateria),
    }

    def resultado(estado: str, cargar: bool, motivo: str, consigna: int | None = None) -> Decision:
        if cargar:
            memoria.consigna, memoria.alcanzada = consigna, None
        elif memoria.cargando and estado == CARGADA:
            memoria.alcanzada = ahora.isoformat()
        memoria.cargando = cargar
        return Decision(estado, cargar, motivo, consigna, datos)

    def plan_de(soc: float, sol: list[float], desde: float) -> Plan:
        return planear(
            soc,
            lectura.consumo,
            sol,
            lectura.tramos,
            ajustes.bateria,
            potencia_red=ajustes.potencia_red,
            desde=desde,
            fin_valle=fin,
            margen_prevision=ajustes.margen_prevision,
            soc_maximo=ajustes.soc_maximo,
            cubrir=cubrir,
        )

    if hora < fin:
        # ── La madrugada de hoy: se decide y, si hace falta, se carga ──
        hoy = ahora.date().isoformat()
        if memoria.noche != hoy:
            memoria.noche, memoria.cargando, memoria.consigna, memoria.alcanzada = hoy, False, None, None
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
        assert lectura.soc is not None and lectura.sol_hoy is not None
        plan = plan_de(lectura.soc, lectura.sol_hoy, hora)
        datos.update(plan.resumen())
        # Lo necesario al fin del Valle más lo que la batería perderá (parada)
        # o ganará (con el sol de primera hora) hasta entonces.
        exacta = min(plan.meta + lectura.soc - plan.soc_sin_cargar, ajustes.soc_maximo)
        consigna = min(math.ceil(exacta), math.floor(ajustes.soc_maximo))
        datos["consigna"] = consigna
        if hora < decide:
            return resultado(ESPERANDO, False, f"Se decide a las {ajustes.hora_decision:%H:%M}.")
        hace_falta = f"{a_las} hacen falta {_pct(plan.meta)} para no importar {en} ({_cuentas(plan, cubrir)})"
        cargar = lectura.soc < (exacta if memoria.cargando else exacta - HISTERESIS)
        if cargar:
            motivo = f"Cargando desde la red hasta el {consigna} %: {hace_falta}."
            if not plan.alcanza:
                motivo += f" Esta noche solo cabe hasta el {_pct(plan.soc_posible)}."
            return resultado(CARGANDO, True, motivo, consigna)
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
    assert lectura.soc is not None and lectura.sol_manana is not None
    # El SOC con el que se llegará a la madrugada: lo que queda de hoy.
    if lectura.con_periodos_hoy is False:
        tramos_hoy, consumo_hoy = dia_de_valle(lectura.soc_minimo_valle), lectura.consumo_valle
    else:
        tramos_hoy, consumo_hoy = lectura.tramos, lectura.consumo
    sol_hoy = [v * (1 - ajustes.margen_prevision / 100) for v in (lectura.sol_hoy or [0.0] * 24)]
    soc_noche = simula_dia(lectura.soc, consumo_hoy, sol_hoy, tramos_hoy, ajustes.bateria, desde=hora).soc
    plan = plan_de(soc_noche, lectura.sol_manana, decide)
    datos.update(plan.resumen())
    datos["soc_medianoche"] = round(soc_noche, 1)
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
