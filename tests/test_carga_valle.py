"""Pruebas de Carga Valle. Se ejecutan sin pytest:

    /tmp/hav/bin/python tests/test_carga_valle.py

Tres bloques, como en Termo Solar: los ficheros estáticos, la decisión pura
(`plan.py`) con casos hechos a mano, y un Home Assistant real (el del venv)
en un directorio temporal con la integración enlazada en
`custom_components/`. Las entradas son estados puestos a mano, el consumo
del historial lo da la prueba y el reloj de la integración se mueve desde
ella.

Todos los valores son inventados (batería de 10 kWh, 4 kW de red, tramos del
inversor y consumos de ejemplo): este repositorio es público.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from itertools import pairwise
import dataclasses
import json
import logging
import math
import shutil
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
BASE = RAIZ / "custom_components" / "carga_valle"
DOMINIO = "carga_valle"
MADRID = ZoneInfo("Europe/Madrid")

fallos: list[str] = []


def comprobar(condicion: bool, etiqueta: str) -> None:
    if condicion:
        print(f"  OK    {etiqueta}")
    else:
        print(f"  FALLO {etiqueta}")
        fallos.append(etiqueta)


def casi(a: float, b: float, tolerancia: float = 1e-6) -> bool:
    return abs(a - b) <= tolerancia


def _hora(texto: str, dia: str = "2026-11-18") -> datetime:
    """Hora local de Madrid (el 18/11/2026 es miércoles)."""
    return datetime.fromisoformat(f"{dia}T{texto}").replace(tzinfo=MADRID)


def _horas(valor: float, desde: int = 0, hasta: int = 24) -> list[float]:
    """24 valores: `valor` entre dos horas y 0 en el resto."""
    return [valor if desde <= h < hasta else 0.0 for h in range(24)]


SENSORES = (
    "estado", "motivo", "objetivo", "energia", "importacion_prevista", "consumo_casa",
    "soc_estimado", "margen_soc", "ultima_carga_completa", "dias_sin_carga_completa",
)
NUMEROS = ("margen_prevision", "prudencia", "dias_correccion", "deriva_soc")
BINARIOS = ("orden", "carga_correccion", "carga_sin_arrancar")
ENTIDADES = (
    [f"sensor.carga_valle_{k}" for k in SENSORES]
    + [f"number.carga_valle_{k}" for k in NUMEROS]
    + [f"binary_sensor.carga_valle_{k}" for k in BINARIOS]
    + ["switch.carga_valle_control", "switch.carga_valle_sol_termina"]
)


# ── Ficheros estáticos ───────────────────────────────────────────────


def test_ficheros() -> None:
    print("\nManifest, traducciones e icono")
    manifest = json.loads((BASE / "manifest.json").read_text("utf-8"))
    comprobar(
        "github.com/MaxiBass/" in manifest.get("documentation", "") and "issue_tracker" in manifest,
        "manifest apunta al repo (documentation, issue_tracker)",
    )
    comprobar(manifest.get("single_config_entry") is True, "una sola entrada por instalación")
    comprobar(manifest.get("requirements") == [] and manifest.get("after_dependencies") == ["recorder"],
              "sin dependencias externas; el recorder, si está, antes")
    comprobar(list(manifest)[:2] == ["domain", "name"] and list(manifest)[2:] == sorted(list(manifest)[2:]),
              "claves del manifest en el orden de Home Assistant")

    es = json.loads((BASE / "translations" / "es.json").read_text("utf-8"))
    en = json.loads((BASE / "translations" / "en.json").read_text("utf-8"))
    cadenas = json.loads((BASE / "strings.json").read_text("utf-8"))

    def claves(d: dict, prefijo: str = "") -> set[str]:
        salida = set()
        for k, v in d.items():
            salida |= claves(v, f"{prefijo}{k}.") if isinstance(v, dict) else {f"{prefijo}{k}"}
        return salida

    comprobar(claves(es) == claves(en), "es.json y en.json tienen las mismas claves")
    comprobar(es == cadenas, "strings.json coincide con es.json")
    comprobar(es != en, "en.json no es una copia de es.json")

    iconos = json.loads((BASE / "icons.json").read_text("utf-8"))["entity"]
    esperado = {"sensor": set(SENSORES), "number": set(NUMEROS), "binary_sensor": set(BINARIOS), "switch": {"control", "sol_termina"}}
    comprobar(
        {d: set(v) for d, v in iconos.items()} == {d: set(v) for d, v in es["entity"].items()} == esperado,
        "cada entidad tiene nombre e icono",
    )
    from custom_components.carga_valle import plan
    from custom_components.carga_valle.const import (
        AJUSTES_POR_DEFECTO, CONF_AVISO, FUENTES, INSTALACION_POR_DEFECTO, NUMEROS as LIMITES, SUGERIDAS,
    )

    comprobar(set(es["entity"]["sensor"]["estado"]["state"]) == set(plan.ESTADOS)
              == set(iconos["sensor"]["estado"]["state"]),
              "todos los estados del sensor «Estado» están traducidos y con icono")
    campos = set(es["config"]["step"]["user"]["data"])
    comprobar(campos == set(FUENTES) | set(INSTALACION_POR_DEFECTO) | {"capacidad_bateria", "potencia_red", "aviso_entidades"}
              == set(es["options"]["step"]["init"]["data"])
              == set(es["config"]["step"]["user"]["data_description"])
              == set(en["config"]["step"]["user"]["data_description"]),
              "el formulario tiene texto para cada campo, en el alta y en Configurar")
    comprobar(set(SUGERIDAS) == set(FUENTES) - {CONF_AVISO},
              "cada entidad de origen tiene su sugerencia, salvo el destino de los avisos")
    comprobar(all(LIMITES[k][0] <= AJUSTES_POR_DEFECTO[k] <= LIMITES[k][1] for k in LIMITES),
              "los valores por defecto caben en los límites de sus entidades")
    comprobar(AJUSTES_POR_DEFECTO["control"] is False, "«Control» viene apagado: simulación")
    hacs = json.loads((RAIZ / "hacs.json").read_text("utf-8"))
    comprobar(bool(hacs.get("homeassistant")) and hacs.get("name") == "Carga Valle",
              "hacs.json indica el nombre y la versión mínima de HA")

    from PIL import Image

    tamanos = {}
    for nombre in ("icon.png", "icon@2x.png"):
        ruta = BASE / "brand" / nombre
        tamanos[nombre] = Image.open(ruta).size if ruta.exists() else None
    comprobar(tamanos == {"icon.png": (256, 256), "icon@2x.png": (512, 512)},
              f"icono propio en brand/ con los tamaños de HA {tamanos}")


# ── La decisión pura ─────────────────────────────────────────────────


def test_plan() -> None:
    from custom_components.carga_valle import plan
    from custom_components.carga_valle.plan import (
        Ajustes, Bateria, Lectura, Memoria, Tramo, decidir, objetivo, planear, simula_dia,
    )

    # Un punto de SOC: 0,1 kWh de sol, 0,125 de red; a la casa llegan 0,08.
    bat = Bateria(kwh_sol=0.1, kwh_red=0.125, kwh_casa=0.08, drenaje=0.5)
    tramos = plan.tramos_2_0td([100, 30, 20, 50, 20, 30])
    plano = [0.4] * 24
    oscuro = [0.0] * 24

    print("\nModelo: tramos y batería")
    horas = plan.por_horas(tramos)
    comprobar([t.periodo for t in horas] == ["valle"] * 8 + ["llano"] * 2 + ["punta"] * 4 + ["llano"] * 4
              + ["punta"] * 4 + ["llano"] * 2, "los periodos de la 2.0TD, hora a hora")
    comprobar([horas[h].soc_minimo for h in (0, 9, 12, 15, 20, 23)] == [100, 30, 20, 50, 20, 30],
              "cada hora con el SOC mínimo de su tramo")
    comprobar(all(t.periodo == "valle" and t.soc_minimo == 100 for t in plan.por_horas(plan.dia_de_valle())),
              "un día de Valle entero: Valle las 24 h y la batería sin descargar")
    raro = plan.por_horas([Tramo(6, "llano", 40), Tramo(1, "valle", 100)])
    comprobar(raro[0].inicio == 6 and raro[1].inicio == 1 and raro[6].inicio == 6,
              "antes del primer tramo rige el último (viene del día anterior)")
    tipica = Bateria.tipica(10.0)
    comprobar(casi(tipica.kwh_sol, 0.1 / 0.98) and casi(tipica.kwh_red, 0.1 / 0.9) and casi(tipica.kwh_casa, 0.094)
              and casi(tipica.drenaje, 0.5), "batería típica de 10 kWh: 98 / 90 / 94 % y 50 W parada")

    print("\nDías de tarifa")
    from datetime import date
    comprobar(plan.dia_con_periodos(date(2026, 11, 18)) and not plan.dia_con_periodos(date(2026, 11, 21))
              and not plan.dia_con_periodos(date(2026, 11, 22)), "de lunes a viernes, sí; sábado y domingo, no")
    comprobar(not plan.dia_con_periodos(date(2026, 12, 8)) and not plan.dia_con_periodos(date(2027, 1, 6))
              and plan.dia_con_periodos(date(2027, 3, 19)) and plan.dia_con_periodos(date(2026, 10, 9)),
              "festivos nacionales de fecha fija, Valle; los autonómicos, días normales")

    print("\nConsumo previsto: el perfil")
    perfil = plan.Perfil()
    comprobar(perfil.prevision(1.0) == [plan.CONSUMO_INICIAL] * 24 and perfil.dias == 0,
              "sin aprender nada prevé el consumo inicial")
    perfil.aprende([1.0] * 12 + [None] * 12)
    comprobar(perfil.prevision(2.0)[0] == 1.0 and perfil.prevision(2.0)[23] == plan.CONSUMO_INICIAL
              and perfil.dias == 1, "el primer día es la media, sin desviación; las horas sin medida no cuentan")
    perfil.aprende([2.0] * 24)
    comprobar(casi(perfil.media[0], 1.2) and casi(perfil.varianza[0], 0.16) and perfil.media[23] == 2.0,
              "media móvil 0,2: 1 → 1,2; varianza 0,8 × (0 + 0,2 × 1²) = 0,16")
    comprobar(casi(perfil.prevision(0.0)[0], 1.2) and casi(perfil.prevision(1.0)[0], 1.6)
              and casi(perfil.prevision(2.0)[0], 2.0), "prudencia 1: la media más una desviación (0,4)")
    perfil.aprende([None] * 24)
    comprobar(perfil.dias == 2, "un día sin ninguna medida no se cuenta")
    copia = plan.Perfil.desde_dict(json.loads(json.dumps(perfil.a_dict())))
    comprobar(copia == perfil, "el perfil sobrevive a pasar por JSON")
    comprobar(plan.Perfil.desde_dict({"media": [1.0] * 23, "varianza": [0.0] * 24, "dias": 3}) == plan.Perfil()
              and plan.Perfil.desde_dict({"media": ["x"] * 24, "varianza": [0.0] * 24, "dias": 3}) == plan.Perfil()
              and plan.Perfil.desde_dict(None) == plan.Perfil(), "uno con datos raros se descarta entero")
    serie = [0.5, 0.9, 0.4, 1.4, 0.6, 0.7]
    perfil = plan.Perfil()
    for valor in serie:
        perfil.aprende([valor] * 24)
    media, varianza = serie[0], 0.0
    for valor in serie[1:]:
        d = valor - media
        media, varianza = media + 0.2 * d, 0.8 * (varianza + 0.2 * d * d)
    comprobar(casi(perfil.prevision(1.0)[5], media + varianza ** 0.5), "la misma cuenta que el análisis")

    print("\nModelo: el día hora a hora")
    r = simula_dia(60.0, plano, oscuro, tramos, bat, desde=8)
    comprobar(casi(r.traza[1], 50) and casi(r.traza[5], 30),
              "sin sol, 0,4 kWh/h salen de la batería: 5 puntos por hora (08-14)")
    comprobar(casi(r.traza[9], 28), "de 14 a 18 está por debajo de su mínimo (50): no descarga y pierde 0,5/h")
    comprobar(casi(r.importacion["punta"], 0.96) and casi(r.importacion["llano"], 2.4) and r.importacion["valle"] == 0,
              "Punta de la tarde: 0,64 kWh de batería y 0,96 de red; Llano 14-18 y 22-24 de red")
    comprobar(casi(r.soc, 18) and casi(r.soc_min, 18) and casi(r.soc_max, 60) and len(r.traza) == 16,
              "acaba al 18 % (por debajo del mínimo solo baja por el drenaje)")
    sol = _horas(3.0, 10, 14)
    r = simula_dia(95.0, [0.5] * 24, sol, tramos, bat, desde=8)
    comprobar(casi(r.exportacion, 8.25) and casi(r.traza[2], 100),
              "el sol que sobra llena la batería (17,5 puntos) y el resto se exporta (8,25 kWh)")
    comprobar(casi(r.soc, 37.5) and sum(r.importacion.values()) == 0, "y de noche la casa vive de la batería")
    r = simula_dia(80.0, [0.5] * 24, oscuro, plan.dia_de_valle(), bat)
    comprobar(casi(r.importacion["valle"], 12.0) and casi(r.soc, 68.0),
              "día de Valle entero: todo de la red y la batería parada (solo drenaje)")
    r = simula_dia(50.0, [1.0] * 24, oscuro, tramos, bat, desde=7.5, hasta=8)
    comprobar(casi(r.importacion["valle"], 0.5) and casi(r.soc, 49.75), "una hora empezada cuenta solo su parte")

    print("\nModelo: carga desde la red")
    noche = [1.0] * 24
    r = simula_dia(20.0, noche, oscuro, tramos, bat, hasta=8, objetivo_carga=60, potencia_red=4.0)
    comprobar(casi(r.traza[0], 44) and casi(r.traza[1], 60), "con 4 kW y la casa en 1 kW carga 24 puntos por hora")
    comprobar(casi(r.soc, 60) and casi(r.carga_red, 43 * 0.125) and casi(r.importacion["valle"], 8 + 43 * 0.125),
              "y lo mantiene hasta el fin del Valle reponiendo el drenaje (43 puntos de red en total)")
    r = simula_dia(20.0, [3.6] * 24, oscuro, tramos, bat, hasta=8, objetivo_carga=100, potencia_red=4.0)
    comprobar(casi(r.soc, 45.6), "si la casa gasta 3,6 kW de noche, solo quedan 0,4 kW: 25,6 puntos en 8 h")
    r = simula_dia(20.0, noche, oscuro, tramos, bat, desde=8, objetivo_carga=60, potencia_red=4.0)
    comprobar(r.carga_red == 0, "fuera del Valle no se carga desde la red")
    r = simula_dia(20.0, noche, oscuro, plan.dia_de_valle(), bat, desde=9, hasta=12, objetivo_carga=60,
                   potencia_red=4.0)
    comprobar(r.carga_red == 0, "en un día de Valle entero tampoco carga pasado el fin del Valle")

    print("\nModelo: el SOC que hace falta")
    comprobar(objetivo(plano, oscuro, tramos, bat) == (72, 0.0),
              "sin sol y 0,4 kWh/h hace falta un 72 % a las 08:00: 62 a las 10, 42 a las 14 y 40 a las 18")
    _, queda = objetivo(plano, oscuro, tramos, bat, cubrir=("punta", "llano"))
    comprobar(queda > 0, "cubrir también el Llano es imposible con estos mínimos, y lo dice")
    comprobar(objetivo(plano, _horas(2.0, 9, 17), tramos, bat)[0] == 0, "con sol de sobra basta con cualquier SOC")
    soc, queda = objetivo([2.0] * 24, oscuro, tramos, bat)
    comprobar(soc == 100 and queda > 1, "si ni con el 100 % se evita, pide el 100 % y dice cuánto queda")

    print("\nPlan de una noche")
    p = planear(40.0, plano, oscuro, tramos, bat, potencia_red=4.0)
    comprobar(p.necesario == 72 and p.objetivo == 72 and casi(p.soc_sin_cargar, 36),
              "noche oscura: a las 08:00 llegaría con 36 % (drenaje) y hacen falta 72")
    comprobar(p.alcanza and casi(p.soc_posible, 100) and casi(p.energia, 35 * 0.125),
              "con 3,6 kW libres llega de sobra; la carga son 32 puntos más el drenaje repuesto")
    comprobar(p.sin_carga["punta"] > 1 and p.con_carga["punta"] == 0, "sin cargar importaría en Punta; cargando, no")
    p = planear(40.0, plano, oscuro, tramos, bat, potencia_red=4.0, soc_maximo=70)
    comprobar(p.necesario == 72 and p.meta == 70 and p.objetivo == 70, "sin pasar del máximo del ayudante")
    p = planear(40.0, [3.6] * 8 + [0.4] * 16, oscuro, tramos, bat, potencia_red=4.0)
    comprobar(p.objetivo == 72 and not p.alcanza and casi(p.soc_posible, 65.6),
              "si la casa deja poco hueco de noche, avisa de que no alcanza (65,6 %)")
    p = planear(40.0, plano, _horas(2.0, 9, 17), tramos, bat, potencia_red=4.0)
    comprobar(p.objetivo is None and p.energia == 0 and casi(p.sol, 16 * 0.85),
              "un día de sol no carga; el sol cuenta con el margen del 15 %")
    p = planear(80.0, plano, oscuro, tramos, bat, potencia_red=4.0)
    comprobar(p.objetivo is None and casi(p.soc_sin_cargar, 76), "si la batería ya llega, no carga")
    resumen = json.loads(json.dumps(planear(40.0, plano, oscuro, tramos, bat, potencia_red=4.0).resumen()))
    comprobar(resumen["objetivo"] == 72 and resumen["sin_carga"]["punta"] > 1 and "valle" not in resumen["sin_carga"],
              "el resumen del plan es serializable y sin el Valle")

    print("\nDecisión de madrugada")
    a = Ajustes(bateria=bat, potencia_red=4.0)

    def lectura(hora: str, dia: str = "2026-11-18", **cambios) -> Lectura:
        base = dict(tramos=tramos, soc=40.0, con_periodos_hoy=True, con_periodos_manana=True,
                    sol_hoy=oscuro, sol_manana=oscuro, consumo=plano, consumo_valle=plano)
        return Lectura(ahora=_hora(hora, dia), **{**base, **cambios})

    d = decidir(lectura("01:00", con_periodos_hoy=False), a, Memoria())
    comprobar(d.estado == plan.DIA_VALLE and not d.cargar, "un día de Valle entero no carga")
    d = decidir(lectura("01:00", soc=None), a, Memoria())
    comprobar(d.estado == plan.SIN_DATOS and not d.cargar and "SOC" in d.motivo, "sin SOC no carga, y lo dice")
    d = decidir(lectura("01:00", sol_hoy=None), a, Memoria())
    comprobar(d.estado == plan.SIN_DATOS and not d.cargar and "previsión" in d.motivo, "sin previsión tampoco")
    d = decidir(lectura("01:00", con_periodos_hoy=None), a, Memoria())
    comprobar(d.estado == plan.SIN_DATOS and not d.cargar, "ni sin saber si hoy hay periodos")
    m = Memoria()
    d = decidir(lectura("00:02"), a, m)
    comprobar(d.estado == plan.ESPERANDO and not d.cargar and "00:05" in d.motivo, "antes de las 00:05 espera")
    d = decidir(lectura("00:05"), a, m)
    comprobar(d.estado == plan.CARGANDO and d.cargar and d.consigna == 76 and d.datos["objetivo"] == 72,
              "a las 00:05 de un día oscuro carga: 72 % a las 08:00 más 4 puntos de drenaje → consigna 76")
    comprobar("76 %" in d.motivo and "72 %" in d.motivo and "Punta" in d.motivo, f"y explica por qué: {d.motivo}")
    d = decidir(lectura("00:30", soc=None), a, m)
    comprobar(d.estado == plan.SIN_DATOS and d.cargar and d.consigna == 76,
              "un hueco en el SOC no corta la carga empezada")
    d = decidir(lectura("01:30", soc=70.0), a, m)
    comprobar(d.estado == plan.CARGANDO and d.cargar and d.consigna == 76, "sigue cargando hasta la consigna")
    d = decidir(lectura("02:00", soc=76.0), a, m)
    comprobar(d.estado == plan.CARGADA and not d.cargar and m.alcanzada == _hora("02:00").isoformat(),
              "al llegar, para y apunta la hora")
    d = decidir(lectura("04:00", soc=75.0), a, m)
    comprobar(d.estado == plan.CARGADA and not d.cargar and "02:00" in d.motivo,
              "lo que pierde parada no hace volver a cargar")
    copia = Memoria.desde_dict(json.loads(json.dumps(m.a_dict())))
    comprobar(copia == m, "la memoria sobrevive a pasar por JSON")
    comprobar(Memoria.desde_dict({"cargando": "sí", "consigna": True, "noche": 3, "otra": 1}) == Memoria(),
              "una memoria con valores raros no rompe el arranque")
    d = decidir(lectura("04:00", soc=60.0), a, copia)
    comprobar(d.estado == plan.CARGANDO and d.cargar, "si baja de verdad (más de un punto), vuelve a cargar")
    d = decidir(lectura("00:05", dia="2026-11-19", soc=60.0), a, copia)
    comprobar(copia.noche == "2026-11-19" and copia.alcanzada is None and d.estado == plan.CARGANDO,
              "cada madrugada empieza de cero")
    m = Memoria()
    d = decidir(lectura("00:05", soc=75.5), a, m)
    comprobar(not d.cargar and d.estado == plan.NO_HACE_FALTA, "por menos de un punto no se pone a cargar")
    d = decidir(lectura("00:05", sol_hoy=_horas(2.0, 9, 17)), a, Memoria())
    comprobar(d.estado == plan.NO_HACE_FALTA and not d.cargar and "el sol previsto basta" in d.motivo,
              f"un día de sol no hace falta: {d.motivo}")
    d = decidir(lectura("00:05", consumo=[3.6] * 8 + [0.4] * 16), a, Memoria())
    comprobar(d.cargar and "solo cabe" in d.motivo, "si no alcanza, carga lo que pueda y lo avisa")
    m = Memoria()
    decidir(lectura("07:00"), a, m)
    d = decidir(lectura("08:00"), a, m)
    comprobar(not d.cargar and not m.cargando, "al acabar el Valle deja de mandar cargar")

    print("\nDe día: lo que hará esta noche")
    d = decidir(lectura("20:00", con_periodos_manana=False), a, Memoria())
    comprobar(d.estado == plan.DIA_VALLE and not d.cargar and "Mañana" in d.motivo, "víspera de un día de Valle")
    d = decidir(lectura("20:00", sol_manana=None), a, Memoria())
    comprobar(d.estado == plan.ESPERANDO and "previsión solar de mañana" in d.motivo, "sin la previsión de mañana, espera")
    d = decidir(lectura("20:00", soc=60.0), a, Memoria())
    comprobar(d.estado == plan.CARGARA and not d.cargar and d.datos["objetivo"] == 72 and d.datos["soc_medianoche"] < 60,
              f"mañana oscuro: avisa de que cargará, sin mandar nada: {d.motivo}")
    d = decidir(lectura("20:00", soc=60.0, sol_manana=_horas(2.0, 9, 17)), a, Memoria())
    comprobar(d.estado == plan.NO_HACE_FALTA and not d.cargar, "mañana con sol: no hará falta")
    d = decidir(lectura("23:00", soc=60.0, con_periodos_hoy=False), a, Memoria())
    comprobar(casi(d.datos["soc_medianoche"], 59.5), "un domingo la batería no baja por la noche (solo drenaje)")

    print("\nPrecios: qué periodos cubrir")
    from custom_components.carga_valle.plan import Precios, a_cubrir
    # Con esta batería un kWh de Valle llega a la casa costando 0,125 / 0,08
    # = 1,5625 veces su precio.
    habitual = Precios(valle=0.06, llano=0.11, punta=0.22, excedentes=0.05)
    comprobar(a_cubrir(None, bat) == ("punta",), "sin precios, solo la Punta (como siempre)")
    cuentas = plan.cuentas_precios(habitual, bat)
    comprobar(casi(cuentas["valle_en_casa"], 0.09375, 1e-4) and casi(cuentas["ahorro_punta"], 0.12625, 1e-4)
              and casi(cuentas["ahorro_llano"], 0.01625, 1e-4) and casi(cuentas["perdida_si_sobra"], 0.03125, 1e-4),
              "Valle a 0,06 llega a 0,094; gana 0,126 en Punta y 0,016 en Llano; sobrar cuesta 0,031")
    comprobar(a_cubrir(habitual, bat) == ("punta",), "con precios habituales, solo la Punta")
    sin_excedentes = Precios(valle=0.06, llano=0.11, punta=0.22)
    comprobar(casi(plan.perdida_por_kwh(sin_excedentes, bat), 0.09375) and a_cubrir(sin_excedentes, bat) == ("punta",),
              "sin cobrar excedentes sobrar cuesta todo el Valle, pero la Punta sigue compensando")
    barato = Precios(valle=0.03, llano=0.11, punta=0.22, excedentes=0.05)
    comprobar(a_cubrir(barato, bat) == ("llano", "punta"), "con el Valle muy barato, también el Llano")
    plano_precio = Precios(valle=0.15, llano=0.15, punta=0.15, excedentes=0.05)
    comprobar(a_cubrir(plano_precio, bat) == (), "con todo al mismo precio, nada")
    d = decidir(lectura("00:05", precios=habitual), a, Memoria())
    comprobar(d.cargar and d.consigna == 76 and d.datos["cubre"] == ["punta"] and "en Punta" in d.motivo
              and casi(d.datos["precios"]["ahorro_punta"], 0.12625, 1e-4),
              "con precios habituales decide como sin ellos, y enseña las cuentas")
    d = decidir(lectura("00:05", precios=barato, tramos=plan.tramos_2_0td([100, 20, 20, 20, 20, 20])), a, Memoria())
    sin = decidir(lectura("00:05", tramos=plan.tramos_2_0td([100, 20, 20, 20, 20, 20])), a, Memoria())
    comprobar(d.cargar and d.consigna > sin.consigna and d.datos["cubre"] == ["llano", "punta"]
              and "en Llano ni en Punta" in d.motivo,
              f"cubriendo también el Llano pide más ({d.consigna} frente a {sin.consigna} %): {d.motivo}")
    m = Memoria()
    d = decidir(lectura("00:05", precios=plano_precio), a, m)
    comprobar(d.estado == plan.NO_HACE_FALTA and not d.cargar and not m.cargando and "no compensa" in d.motivo
              and "0,234 €/kWh" in d.motivo, f"si no compensa, no carga y lo explica: {d.motivo}")
    d = decidir(lectura("20:00", soc=60.0, precios=plano_precio), a, Memoria())
    comprobar(d.estado == plan.NO_HACE_FALTA and "esta noche no se cargará" in d.motivo, "y de día lo avisa")

    print("\nDeriva del SOC del BMS y carga de corrección")
    reales = plan.tramos_reales(plan.tramos_2_0td([100, 30, 20, 50, 5, 30]), 8.0)
    comprobar([t.soc_minimo for t in reales] == [100, 22, 12, 42, 0, 22],
              "los mínimos del inversor, en la escala real: 8 puntos menos (sin bajar de 0); el 100 sigue en 100")
    sin = decidir(lectura("00:05"), a, Memoria())
    d = decidir(lectura("00:05", soc=50.0, deriva=10.0, dias_sin_llenar=1.0), a, Memoria())
    comprobar(d.cargar and not d.correccion and d.datos["soc_estimado"] == 40.0 and d.consigna == sin.consigna
              and "del BMS (unos 66 % reales; marca 10 puntos de más)" in d.motivo,
              f"10 puntos de deriva, sola, no cambia la consigna en la escala del BMS (los mínimos del inversor "
              f"también van en ella), pero lo explica: {d.motivo}")
    d = decidir(lectura("00:05", soc=65.0, deriva=25.0, dias_sin_llenar=1.0), a, Memoria())
    comprobar(d.cargar and d.consigna == sin.consigna + 5,
              "con 25 la batería se vacía de verdad antes de que el BMS marque el mínimo de la Punta (20): "
              "carga 5 puntos más")
    d = decidir(lectura("00:05", deriva=0.0, dias_sin_llenar=0.1), a, Memoria())
    comprobar(d.consigna == sin.consigna and "del BMS" not in d.motivo, "recién llena, como siempre")
    m = Memoria()
    d = decidir(lectura("00:02", deriva=6.25, dias_sin_llenar=2.5), a, m)
    comprobar(d.estado == plan.ESPERANDO and not d.cargar and "corrección" in d.motivo,
              "2,5 días sin llenarse a las 00:02: al acabar el día serán 3,5; espera a las 00:05 y lo anuncia")
    d = decidir(lectura("00:05", deriva=6.25, dias_sin_llenar=2.5), a, m)
    comprobar(d.estado == plan.CARGANDO and d.cargar and d.correccion and d.consigna == 100
              and d.datos["correccion"] is True and d.motivo.startswith("Carga de corrección: 2 días sin llenarse"),
              f"a las 00:05, sin sol que la llene, carga de corrección hasta el 100 %: {d.motivo}")
    d = decidir(lectura("00:05", deriva=6.25, dias_sin_llenar=2.5, sol_hoy=_horas(4.0, 9, 16)), a, Memoria())
    comprobar(not d.correccion, "si el sol de hoy la va a llenar, no hay carga de corrección")
    d = decidir(lectura("00:05", deriva=6.25, dias_sin_llenar=1.5), a, Memoria())
    comprobar(not d.correccion, "con 1,5 días (2,5 al acabar el día) aún no toca")
    d = decidir(lectura("01:00", con_periodos_hoy=False, deriva=7.5, dias_sin_llenar=3.0), a, Memoria())
    comprobar(d.cargar and d.correccion, "también en un día de Valle entero")
    d = decidir(lectura("00:05", deriva=0.0, dias_sin_llenar=None), a, Memoria())
    comprobar(not d.correccion and d.consigna == sin.consigna, "sin saber cuándo se llenó, nada de esto")
    sol_bueno = _horas(4.0, 9, 16)
    alto = dict(soc=97.0, deriva=6.4, dias_sin_llenar=2.54, sol_hoy=sol_bueno)
    comprobar(not decidir(lectura("00:56", **alto), a, Memoria()).correccion,
              "con el SOC ya alto y sol, una noche sin corrección empezada no la empezaría")
    d = decidir(lectura("00:56", **alto), a, m)
    comprobar(d.estado == plan.CARGANDO and d.cargar and d.correccion and d.consigna == 100
              and "empezada a las 00:05" in d.motivo,
              f"pero la empezada a las 00:05 sigue hasta llenarse aunque el sol ya bastara (13-dic): {d.motivo}")
    m = Memoria.desde_dict(m.a_dict())
    d = decidir(lectura("01:30", **dict(alto, soc=None)), a, m)
    comprobar(d.cargar and d.correccion and m.correccion is not None,
              "se guarda en disco y sigue aunque falte el SOC")
    d = decidir(lectura("03:00", soc=100.0, deriva=0.0, dias_sin_llenar=0.01), a, m)
    comprobar(d.estado == plan.CARGADA and not d.cargar and not d.correccion and "Llena a las 02:45" in d.motivo,
              f"en cuanto se llena, la carga de corrección se da por hecha: {d.motivo}")
    d = decidir(lectura("04:00", soc=99.0, deriva=0.0, dias_sin_llenar=0.05, sol_hoy=sol_bueno), a, m)
    comprobar(d.estado == plan.CARGADA and not d.cargar, "y no vuelve a cargar esa noche")
    d = decidir(lectura("00:05", soc=80.0, deriva=40.0, dias_sin_llenar=1.0), a, Memoria())
    comprobar(d.cargar and d.correccion and d.consigna == 100 and "hasta llenarla" in d.motivo,
              f"si lo que hace falta más la deriva pasa del 100 %, también hay que llenarla: {d.motivo}")
    m = Memoria()
    d = decidir(lectura("00:05", soc=80.0, deriva=40.0, dias_sin_llenar=1.0), a, m)
    comprobar(d.correccion and m.correccion is None and d.datos["necesario"] > 60,
              "pero no queda apuntada como carga de corrección, y las cuentas de la noche se siguen publicando")
    d = decidir(lectura("00:06", soc=80.0, deriva=40.0, dias_sin_llenar=1.0, sol_hoy=_horas(4.0, 8, 17)), a, m)
    comprobar(not d.cargar and not d.correccion,
              f"si la previsión mejora, se vuelve a decidir y ya no hace falta: {d.motivo}")
    m = Memoria()
    d = decidir(lectura("00:05", soc=60.0, deriva=6.25, dias_sin_llenar=2.5), a, m)
    d2 = decidir(lectura("00:06", soc=60.0, deriva=6.25, dias_sin_llenar=2.5), a, m)
    comprobar(all(x.correccion and x.datos["necesario"] > 60 and x.datos["sin_carga"]["punta"] > 0
                  and casi(x.datos["energia_kwh"], (100 - 53.75) * bat.kwh_red, 0.01) for x in (d, d2)),
              "en una carga de corrección por días también se publican, con los kWh que pide llenarla")
    d = decidir(lectura("20:00", deriva=5.0, dias_sin_llenar=2.0), a, Memoria())
    comprobar(d.estado == plan.CARGARA and d.correccion and not d.cargar and "corrección" in d.motivo,
              "de día avisa de la carga de corrección de esta noche (mañana al acabar serán 3,2 días)")
    d = decidir(lectura("20:00", deriva=2.5, dias_sin_llenar=1.0, con_periodos_manana=False), a, Memoria())
    comprobar(d.estado == plan.DIA_VALLE and not d.correccion, "y con 2,2 días al acabar mañana, aún no")

    print("\nEl SOC necesario, sin saltos (21-dic)")
    # Un día en el que ni con el 100 % se evita toda la Punta: cada kWh de sol
    # de más no puede subir de golpe lo que se pide por unas migajas.
    casa = [0.9] * 8 + [1.6] * 16
    forma = [0.0] * 9 + [0.1, 0.15, 0.2, 0.2, 0.15, 0.1, 0.07, 0.03] + [0.0] * 7
    reparto = plan.tramos_2_0td([100, 30, 20, 60, 20, 40])
    grande = plan.Bateria.tipica(16.0)
    pedidos = [objetivo(casa, [k / 10 * x for x in forma], reparto, grande) for k in range(40, 180, 2)]
    saltos = [b[0] - a_[0] for a_, b in pairwise(pedidos) if a_[1] - b[1] < 0.2 and b[0] > a_[0]]
    comprobar(max(saltos, default=0) <= 4,
              f"con más sol no pide de golpe mucha más carga por unas migajas (saltos {saltos})")
    comprobar(pedidos[0][0] == 100 and pedidos[0][1] > 0, "con poco sol sigue pidiendo todo lo que evita Punta")
    caro = Precios(valle=0.10, llano=0.12, punta=0.21, excedentes=0.0)
    comprobar(objetivo(plano, oscuro, tramos, bat, precios=caro) == (72, 0.0),
              "si la Punta se puede evitar entera sin tirar sol, se evita, con cualquier precio que compense")

    print("\nLo que cabe cargar de noche, con el consumo medio")
    d = decidir(lectura("00:05", consumo=[3.8] * 8 + [0.4] * 16), a, Memoria())
    d2 = decidir(lectura("00:05", consumo=[3.8] * 8 + [0.4] * 16, consumo_medio=[1.0] * 24), a, Memoria())
    comprobar("solo cabe hasta" in d.motivo and "solo cabe" not in d2.motivo and d2.consigna == d.consigna
              and d2.datos["necesario"] == d.datos["necesario"],
              "la prudencia no hace creer que no cabe, ni cambia lo que hace falta de día")

    print("\nLa casa se come lo que se puede importar (17-dic)")
    d = decidir(lectura("00:05", deriva=6.25, dias_sin_llenar=2.5, consumo_ahora=3.6), a, Memoria())
    comprobar(d.cargar and d.correccion and d.consigna == 100 and d.datos["libre_kw"] == 0.4
              and "La casa gasta 3,6 kW de 4 kW: no se llenará esta noche (unos 59 % reales" in d.motivo
              and "no se llenará esta noche" in d.motivo,
              f"la carga de corrección sigue (la energía de Valle sirve igual), pero dice que no se llenará: {d.motivo}")
    d = decidir(lectura("00:05", deriva=6.25, dias_sin_llenar=2.5, consumo_ahora=0.5), a, Memoria())
    comprobar(d.cargar and d.correccion and "La casa gasta" not in d.motivo and d.datos["al_paso"] == 100.0,
              "si la casa deja sitio, nada que decir")
    d = decidir(lectura("00:05", consumo_ahora=3.8), a, Memoria())
    comprobar(d.cargar and d.consigna == 76 and "La casa gasta 3,8 kW de 4 kW: a este paso llegará hasta unos 53 % a las 08:00" in d.motivo,
              f"una carga normal también dice hasta dónde llegará a este paso: {d.motivo}")
    d = decidir(lectura("00:05", consumo_ahora=1.0), a, Memoria())
    comprobar("La casa gasta" not in d.motivo, "y nada si llega a la consigna")
    d = decidir(lectura("20:00", deriva=5.0, dias_sin_llenar=2.0, consumo_valle=[3.8] * 24, consumo=[3.8] * 24),
                a, Memoria())
    comprobar(d.estado == plan.CARGARA and d.correccion and "Con el consumo previsto solo cabe hasta" in d.motivo,
              f"de día avisa si con el consumo previsto no cabe llenarla: {d.motivo}")
    d = decidir(lectura("20:00", deriva=5.0, dias_sin_llenar=2.0), a, Memoria())
    comprobar(d.estado == plan.CARGARA and "solo cabe" not in d.motivo, "y no si cabe")

    print("\nCarga de corrección con el sol")
    medio = _horas(1.2, 9, 16)
    corr = dict(deriva=6.25, dias_sin_llenar=2.5, sol_hoy=medio)
    m = Memoria()
    d = decidir(lectura("00:02", **corr), a, m)
    comprobar(d.estado == plan.ESPERANDO and "con el sol" in d.motivo, "antes de las 00:05 lo anuncia")
    d = decidir(lectura("00:05", **corr), a, m)
    comprobar(d.estado == plan.CARGANDO and d.cargar and not d.correccion and d.consigna == 73
              and d.datos["correccion_sol"] == 73 and m.intento_sol is not None and "terminará de llenar" in d.motivo,
              f"el sol no la llena solo pero sí desde el 62 % real: carga hasta ahí más 5 puntos y la deriva, "
              f"y la casa corta por SOC como siempre: {d.motivo}")
    d = decidir(lectura("00:05", **corr), Ajustes(bateria=bat, potencia_red=4.0, sol_termina=False), Memoria())
    comprobar(d.cargar and d.correccion and d.consigna == 100, "con «Que el sol termine…» apagado, la llena la red")
    d = decidir(lectura("01:00", **dict(corr, soc=65.0)), a, m)
    comprobar(d.cargar and d.consigna == 73, "a mitad de carga sigue con la misma consigna")
    m = Memoria.desde_dict(m.a_dict())
    d = decidir(lectura("02:00", **dict(corr, soc=73.0)), a, m)
    comprobar(d.estado == plan.CARGADA and not d.cargar and "el sol de hoy la terminará" in d.motivo,
              f"al llegar, cargada (y se guarda en disco): {d.motivo}")
    d = decidir(lectura("03:00", **dict(corr, soc=72.0)), a, m)
    comprobar(d.estado == plan.CARGADA and not d.cargar, "y esa noche no vuelve a cargar")
    d = decidir(lectura("20:00", **dict(corr, soc=50.0, dias_sin_llenar=3.3, sol_manana=medio)), a, m)
    comprobar(d.estado == plan.CARGARA and d.correccion and "con el sol" not in d.motivo,
              "si el sol no la llenó, de día avisa de que esta noche la llenará la red")
    d = decidir(lectura("00:05", "2026-11-19", **dict(corr, dias_sin_llenar=3.5)), a, m)
    comprobar(d.cargar and d.correccion and d.consigna == 100,
              "y a la noche siguiente, sin haberse llenado desde el intento, la llena la red")
    m2 = Memoria(intento_sol=_hora("00:05").isoformat())
    decidir(lectura("00:05", "2026-11-19", **dict(corr, dias_sin_llenar=0.4)), a, m2)
    comprobar(m2.intento_sol is None, "si el sol la llenó, el intento queda olvidado")
    d = decidir(lectura("00:05", **dict(corr, dias_sin_llenar=4.5)), a, Memoria())
    comprobar(d.cargar and d.correccion and d.consigna == 100,
              "con 5,5 días al acabar el día (3 + 2 de tope) la llena la red sin mirar el sol")
    d = decidir(lectura("00:05", **dict(corr, sol_hoy=_horas(0.5, 9, 16))), a, Memoria())
    comprobar(d.cargar and d.correccion and d.consigna == 100,
              "si el sol de hoy no da ni para terminarla, la llena la red")
    d = decidir(lectura("20:00", deriva=5.0, dias_sin_llenar=2.0, sol_manana=medio), a, Memoria())
    comprobar(d.estado == plan.CARGARA and not d.correccion and "con el sol" in d.motivo
              and "terminará de llenar" in d.motivo,
              f"de día avisa de la carga de corrección con el sol: {d.motivo}")

    print("\nCarga de corrección en un día de Valle entero")
    valle = dict(con_periodos_hoy=False, deriva=7.5, dias_sin_llenar=3.0)
    m = Memoria()
    d = decidir(lectura("01:00", **valle), a, m)
    comprobar(d.cargar and d.correccion and m.correccion is not None, "empieza de madrugada, como siempre")
    d = decidir(lectura("10:00", **dict(valle, sol_hoy=medio, consumo_ahora=3.3)), a, m)
    comprobar(d.estado == plan.CARGANDO and d.cargar and d.correccion and d.consigna == 100
              and "sigue de día" in d.motivo and "La casa gasta" not in d.motivo,
              f"a las 10:00, sin llenarse, sigue de día (al precio de Valle, con el sol ayudando): {d.motivo}")
    d = decidir(lectura("15:00", **dict(valle, soc=100.0, deriva=0.0, dias_sin_llenar=0.02)), a, m)
    comprobar(not d.cargar and not d.correccion and d.estado != plan.CARGANDO,
              f"en cuanto se llena, deja de cargar y vuelve a lo de siempre: {d.estado}")
    d = decidir(lectura("16:00", **dict(valle, soc=97.0, deriva=0.1, dias_sin_llenar=0.05)), a, m)
    comprobar(not d.cargar, "y ese día ya no vuelve a empezar")
    m = Memoria()
    d = decidir(lectura("10:00", **valle), a, m)
    comprobar(d.cargar and d.correccion and "hoy es Valle todo el día" in d.motivo and m.correccion is not None,
              f"si no empezó de noche (el inversor parado, HA caído…), empieza de día: {d.motivo}")
    d = decidir(lectura("10:00", **dict(valle, sol_hoy=_horas(4.0, 9, 16))), a, Memoria())
    comprobar(not d.cargar and d.estado != plan.CARGANDO, "si el sol que queda la llena, no hace falta la red")
    d = decidir(lectura("10:00", **dict(valle, con_periodos_hoy=True)), a, Memoria())
    comprobar(not d.cargar, "un día con periodos, de día nunca carga")
    m = Memoria()
    decidir(lectura("01:00", **dict(valle, con_periodos_hoy=True)), a, m)
    d = decidir(lectura("09:00", **dict(valle, con_periodos_hoy=True)), a, m)
    comprobar(m.correccion is not None and not d.cargar,
              "y una corrección empezada de noche en un día con periodos acaba a las 08:00 (Llano)")

    print("\nCarga de corrección: hoy y mañana de Valle entero, con el sol de mañana")
    fuerte = _horas(4.0, 9, 16)
    finde = dict(valle, con_periodos_manana=False, sol_manana=fuerte)
    m = Memoria()
    d = decidir(lectura("01:00", **finde), a, m)
    comprobar(d.estado == plan.DIA_VALLE and not d.cargar and not d.correccion and m.correccion is None
              and "sol de mañana" in d.motivo and d.datos.get("espera_sol") and m.intento_sol is not None,
              f"de madrugada, si el sol de mañana (también Valle entero) la llena, hoy no carga: {d.motivo}")
    d = decidir(lectura("10:00", **finde), a, m)
    comprobar(not d.cargar and d.estado == plan.DIA_VALLE, "y de día tampoco")
    d = decidir(lectura("10:00", **finde), a, Memoria())
    comprobar(not d.cargar and "sol de mañana" in d.motivo, "de día, sin haber decidido de noche, igual")
    d = decidir(lectura("01:00", **dict(finde, con_periodos_manana=True)), a, Memoria())
    comprobar(d.cargar and d.correccion, "si mañana tiene periodos, carga como siempre")
    d = decidir(lectura("10:00", **dict(finde, sol_manana=oscuro)), a, Memoria())
    comprobar(d.cargar and d.correccion, "si el sol de mañana no la llena, carga hoy")
    d = decidir(lectura("01:00", **dict(finde, sol_manana=None)), a, Memoria())
    comprobar(d.cargar and d.correccion, "sin previsión de mañana, carga hoy")
    d = decidir(lectura("10:00", **dict(finde, dias_sin_llenar=4.0)), a, Memoria())
    comprobar(d.cargar and d.correccion, "si mañana ya pasaría del tope (3 + 2 días), no espera")
    d = decidir(lectura("10:00", **finde), dataclasses.replace(a, sol_termina=False), Memoria())
    comprobar(d.cargar and d.correccion, "con «Que el sol termine…» apagado, no espera")
    d = decidir(lectura("10:00", **finde), a, Memoria(intento_sol=_hora("10:00", "2026-11-17").isoformat()))
    comprobar(d.cargar and d.correccion, "si el último intento con el sol no la llenó, no espera")
    m = Memoria()
    decidir(lectura("01:00", **dict(finde, sol_manana=oscuro)), a, m)
    d = decidir(lectura("10:00", **finde), a, m)
    comprobar(d.cargar and d.correccion, "una corrección ya empezada sigue aunque mañana haga sol")


# ── Previsión de Solcast ─────────────────────────────────────────────


def _solcast(dia: date, kwh: float, desde: int = 9, hasta: int = 17) -> dict:
    """Atributos de un sensor de Solcast: `kwh` en cada hora de `desde` a `hasta`."""
    return {"detailedHourly": [
        {"period_start": datetime(dia.year, dia.month, dia.day, h, tzinfo=MADRID).isoformat(),
         "pv_estimate": kwh if desde <= h < hasta else 0.0, "pv_estimate10": 0.0, "pv_estimate90": 0.0}
        for h in range(24)
    ]}


def test_solcast() -> None:
    try:
        from custom_components.carga_valle.gestor import sol_por_horas
    except ImportError:
        print("\nHome Assistant no instalado: se salta la lectura de Solcast")
        return
    from homeassistant.util import dt as dt_util

    dt_util.set_default_time_zone(MADRID)
    print("\nPrevisión de Solcast")
    dia = date(2026, 11, 18)
    sol = sol_por_horas(_solcast(dia, 1.5), dia)
    comprobar(sol == _horas(1.5, 9, 17), "detailedHourly: kWh de cada hora, en hora local")
    comprobar(sol_por_horas(_solcast(dia, 1.5), date(2026, 11, 19)) is None, "si no trae ese día, no hay previsión")
    medias = {"detailedForecast": [
        {"period_start": datetime(2026, 11, 18, 10, m, tzinfo=MADRID), "pv_estimate": kw}
        for m, kw in ((0, 2.0), (30, 3.0))
    ]}
    comprobar(sol_por_horas(medias, dia)[10] == 2.5 and sum(sol_por_horas(medias, dia)) == 2.5,
              "detailedForecast: kW medios por media hora → kWh por hora (y vale con datetime)")
    comprobar(sol_por_horas({"detailedHourly": [{"period_start": "mal", "pv_estimate": 1}]}, dia) is None
              and sol_por_horas({}, dia) is None, "lo que no se entiende se descarta")


# ── Home Assistant real ──────────────────────────────────────────────


class _Registros(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.mensajes: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.mensajes.append(f"{record.name}: {record.getMessage()}")


class Reloj:
    def __init__(self, inicio: datetime) -> None:
        self.t = inicio


async def _arrancar_hass(directorio: Path):
    from homeassistant import bootstrap, config_entries, core, loader
    from homeassistant.core_config import async_process_ha_core_config
    from homeassistant.setup import async_setup_component

    hass = core.HomeAssistant(str(directorio))
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    await loader.async_get_custom_components(hass)
    assert await bootstrap.async_load_base_functionality(hass)
    for dominio in bootstrap.CORE_INTEGRATIONS:
        assert await async_setup_component(hass, dominio, {}), dominio
    await async_process_ha_core_config(hass, {"time_zone": "Europe/Madrid"})
    hass.set_state(core.CoreState.running)
    return hass


FUENTES = {
    "soc": "sensor.deye_battery_soc",
    "consumo": "sensor.deye_load_power",
    "tarifa_hoy": "binary_sensor.tarifa_dia_laborable",
    "tarifa_manana": "binary_sensor.tarifa_dia_laborable_manana",
    "prevision_hoy": "sensor.solcast_pv_forecast_pronostico_hoy",
    "prevision_manana": "sensor.solcast_pv_forecast_pronostico_manana",
    "objetivo_carga": "input_number.cargar_de_grid_soc",
    "interruptor_carga": "input_boolean.cargar_de_grid",
    **{f"minimo_{n}": f"input_number.prog_{n}_soc" for n in range(1, 7)},
    "minimo_valle": "input_number.soc_objetivo_fin_de_semana",
    **{f"precio_{p}": f"input_number.precio_{p}" for p in ("valle", "llano", "punta", "excedentes")},
    "soc_propio": "sensor.bateria_soc_propio",
    "celda_maxima": "sensor.bms_1_bms_cell_voltage_max_value",
    "corriente_bateria": "sensor.bms_1_bms_courant_total",
    "anula_carga": "input_boolean.apagar_carga_de_grid_segun_prevision_solar",
    "estado_inversor": "sensor.deye_overall_state",
    "aviso": "notify.telegram_prueba",
}
# Lo que no se sugiere: el destino de los avisos.
NO_SUGERIDAS = {"aviso"}
# Tramos de ejemplo (inventados).
MINIMOS = (100, 30, 20, 20, 20, 30)
# Un día con medida solo hasta mediodía: no se aprende.
INCOMPLETO = date(2026, 11, 10)


def _consumo_inventado(dia: date, hora: int) -> float:
    """kWh de una hora en la casa de la prueba: más por la tarde, y algo más
    los días impares para que haya variación."""
    if dia.weekday() >= 5:
        return 0.4
    extra = 0.1 if dia.day % 2 else 0.0
    return 0.5 + extra if 18 <= hora < 22 else 0.2 + extra / 2


def _perfiles_esperados(desde: date, hasta: date):
    from custom_components.carga_valle import plan

    laborable, valle = plan.Perfil(), plan.Perfil()
    dia = desde
    while dia <= hasta:
        if dia != INCOMPLETO:
            perfil = laborable if plan.dia_con_periodos(dia) else valle
            perfil.aprende([_consumo_inventado(dia, h) for h in range(24)])
        dia += timedelta(days=1)
    return laborable, valle


async def _recorrido(directorio: Path) -> None:
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    import custom_components.carga_valle.gestor as modulo_gestor
    from custom_components.carga_valle import plan

    registros = _Registros()
    logging.getLogger().addHandler(registros)
    hass = await _arrancar_hass(directorio)
    reloj = Reloj(_hora("20:00", "2026-11-25"))
    modulo_gestor._ahora = lambda: reloj.t
    # El disco, al poco (de verdad, 60 s): ver «guarda en disco al cambiar algo».
    modulo_gestor.RETRASO_GUARDADO = 0.3

    # El historial de mentira: lo que da el recorder, hora a hora.
    llamadas: list[tuple[datetime, datetime]] = []
    falta: set[tuple[date, int]] = set()  # horas que el recorder aún no ha compilado

    async def _leer_consumo(_hass, entity_id: str, inicio: datetime, fin: datetime):
        llamadas.append((inicio, fin))
        horas, t = {}, inicio
        while t < fin:
            local = t.astimezone(MADRID)
            if (local.date(), local.hour) not in falta and not (local.date() == INCOMPLETO and local.hour >= 12):
                horas[t] = _consumo_inventado(local.date(), local.hour)
            t += timedelta(hours=1)
        return horas

    modulo_gestor.leer_consumo = _leer_consumo

    # El máximo de la celda más alta en el historial, hora a hora (UTC).
    maximos: dict[datetime, float] = {}

    async def _leer_maximos(_hass, entity_id: str, inicio: datetime, fin: datetime):
        return {t: v for t, v in maximos.items() if inicio <= t < fin}

    modulo_gestor.leer_maximos = _leer_maximos

    # Y el mínimo del SOC del BMS (para el último vaciado).
    minimos_soc: dict[datetime, float] = {}

    async def _leer_minimos(_hass, entity_id: str, inicio: datetime, fin: datetime):
        return {t: v for t, v in minimos_soc.items() if inicio <= t < fin}

    modulo_gestor.leer_minimos = _leer_minimos

    # Los avisos por notify, de mentira.
    avisos_notify: list[dict] = []

    async def _notify(llamada) -> None:
        avisos_notify.append(dict(llamada.data))

    hass.services.async_register("notify", "send_message", _notify)

    # Un interruptor y un ayudante de mentira: los servicios cambian su
    # estado y se apuntan.
    ordenes: list[tuple[str, str, float | None]] = []

    async def _interruptor(llamada) -> None:
        ids = llamada.data["entity_id"]
        for entity_id in ids if isinstance(ids, list) else [ids]:
            ordenes.append((llamada.service, entity_id, None))
            hass.states.async_set(entity_id, "on" if llamada.service == "turn_on" else "off")

    hass.services.async_register("input_boolean", "turn_on", _interruptor)
    hass.services.async_register("input_boolean", "turn_off", _interruptor)

    async def _poner_valor(llamada) -> None:
        entity_id, valor = llamada.data["entity_id"], float(llamada.data["value"])
        ordenes.append(("set_value", entity_id, valor))
        hass.states.async_set(entity_id, str(valor), hass.states.get(entity_id).attributes)

    hass.services.async_register("input_number", "set_value", _poner_valor)

    def fuente(clave: str, valor, **atributos) -> None:
        hass.states.async_set(FUENTES[clave], str(valor), atributos)

    def soc(valor: float) -> None:
        fuente("soc", valor, unit_of_measurement="%")

    def solcast(hoy: date, kwh_hoy: float, kwh_manana: float) -> None:
        fuente("prevision_hoy", kwh_hoy * 8, unit_of_measurement="kWh", **_solcast(hoy, kwh_hoy))
        manana = hoy + timedelta(days=1)
        fuente("prevision_manana", kwh_manana * 8, unit_of_measurement="kWh", **_solcast(manana, kwh_manana))

    def estado(entity_id: str):
        return hass.states.get(entity_id)

    def gestor():
        return hass.config_entries.async_entries(DOMINIO)[0].runtime_data

    async def decide() -> None:
        gestor().async_actualizar()
        await hass.async_block_till_done(wait_background_tasks=True)

    async def a_las(texto: str, dia: str) -> None:
        reloj.t = _hora(texto, dia)
        await decide()

    async def avanzar(minutos: int) -> None:
        """Pasa el tiempo de minuto en minuto, como el ciclo real."""
        for _ in range(minutos):
            reloj.t += timedelta(minutes=1)
            await decide()

    ESTADO, ORDEN, MOTIVO = "sensor.carga_valle_estado", "binary_sensor.carga_valle_orden", "sensor.carga_valle_motivo"
    OBJETIVO, INTERRUPTOR = FUENTES["objetivo_carga"], FUENTES["interruptor_carga"]

    try:
        soc(40)
        fuente("consumo", 500, unit_of_measurement="W", state_class="measurement")
        fuente("tarifa_hoy", "on")
        fuente("tarifa_manana", "on")
        solcast(date(2026, 11, 25), 0.1, 0.1)
        fuente("objetivo_carga", 100.0, unit_of_measurement="%", min=20.0, max=100.0, step=1.0)
        fuente("interruptor_carga", "off")
        for n, minimo in enumerate(MINIMOS, start=1):
            fuente(f"minimo_{n}", float(minimo), unit_of_measurement="%")
        fuente("minimo_valle", 100.0, unit_of_measurement="%")
        # Precios de ejemplo (inventados), en €/kWh.
        precios = {"valle": 0.09, "llano": 0.12, "punta": 0.21, "excedentes": 0.04}
        for periodo, precio in precios.items():
            fuente(f"precio_{periodo}", precio, unit_of_measurement="EUR/kWh")
        fuente("soc_propio", "unknown", unit_of_measurement="%")  # sin dato: la deriva, por días
        fuente("celda_maxima", 3.30, unit_of_measurement="V")
        fuente("corriente_bateria", 20.0, unit_of_measurement="A")
        fuente("anula_carga", "off", friendly_name="Apagar la carga según la previsión")
        fuente("estado_inversor", "ok", friendly_name="Estado del inversor")
        fuente("aviso", "unknown")
        hass.states.async_set("switch.deye_grid_charge_enabled", "on", {"friendly_name": "Carga de red del inversor"})
        await hass.async_block_till_done()

        print("\n  · alta por el formulario")
        flujo = await hass.config_entries.flow.async_init(DOMINIO, context={"source": "user"})
        sugeridos = {str(k): (k.description or {}).get("suggested_value") for k in flujo["data_schema"].schema}
        comprobar(all(sugeridos.get(k) == v for k, v in FUENTES.items() if k not in NO_SUGERIDAS)
                  and sugeridos.get("aviso") is None
                  and sugeridos.get("aviso_entidades") == ["switch.deye_grid_charge_enabled"],
                  "el formulario sale relleno con las entidades de casa que existen (no el destino de los avisos)")
        datos = {**FUENTES, "capacidad_bateria": 10.0, "potencia_red": 4.0,
                 "aviso_entidades": ["switch.deye_grid_charge_enabled"]}
        r = await hass.config_entries.flow.async_configure(
            flujo["flow_id"], {**datos, "prevision_manana": FUENTES["prevision_hoy"]}
        )
        comprobar(r["type"] == "form" and r["errors"] == {"base": "misma_entidad"},
                  "no admite la misma entidad en dos campos")
        r = await hass.config_entries.flow.async_configure(flujo["flow_id"], datos)
        await hass.async_block_till_done(wait_background_tasks=True)
        entrada = hass.config_entries.async_entries(DOMINIO)[0]
        comprobar(r["type"] == "create_entry" and entrada.state is ConfigEntryState.LOADED, "la entrada se crea y carga")
        r = await hass.config_entries.flow.async_init(DOMINIO, context={"source": "user"})
        comprobar(r["type"] == "abort", "no deja dar de alta una segunda")

        registro = er.async_get(hass)
        comprobar(all(estado(e) is not None for e in ENTIDADES), "están todas las entidades, con su entity_id fijo")
        comprobar(len(er.async_entries_for_config_entry(registro, entrada.entry_id)) == len(ENTIDADES),
                  "y ninguna más")
        dispositivos = dr.async_entries_for_config_entry(dr.async_get(hass), entrada.entry_id)
        comprobar(len(dispositivos) == 1 and dispositivos[0].name == "Carga Valle", "un solo dispositivo")
        comprobar(estado("switch.carga_valle_control").state == "off", "empieza en simulación (Control apagado)")
        comprobar(estado("switch.carga_valle_sol_termina").state == "on",
                  "«Que el sol termine la carga de corrección» viene encendido")

        print("\n  · aprende el consumo de las cuatro últimas semanas")
        g = gestor()
        laborable, valle = _perfiles_esperados(date(2026, 10, 28), date(2026, 11, 24))
        comprobar(llamadas == [(datetime(2026, 10, 28, tzinfo=MADRID), datetime(2026, 11, 25, tzinfo=MADRID))],
                  "al darse de alta lee el historial del 28-oct al 24-nov, en una sola consulta")
        comprobar(g.aprendido_hasta == "2026-11-24" and g.perfiles["laborable"] == laborable
                  and g.perfiles["valle"] == valle,
                  "y aprende lo mismo que plan.Perfil, cada día en su perfil (laborables aparte)")
        comprobar(g.perfiles["laborable"].dias == 19 and g.perfiles["valle"].dias == 8,
                  "19 laborables (el día a medias no cuenta) y 8 de Valle entero")
        atributos = estado("sensor.carga_valle_consumo_casa").attributes
        comprobar(casi(float(estado("sensor.carga_valle_consumo_casa").state), sum(laborable.prevision(1.0)[8:]), 0.01)
                  and atributos["laborable"] == [round(v * 1000) for v in laborable.prevision(1.0)]
                  and atributos["laborable_media"] == [round(v * 1000) for v in laborable.prevision(0.0)]
                  and atributos["dias_laborable"] == 19,
                  "enseña el perfil: previsión con prudencia 1, la media y los días aprendidos")

        print("\n  · de día: lo que hará esta noche")
        comprobar(estado(ESTADO).state == "cargara" and estado(ORDEN).state == "off"
                  and estado(MOTIVO).state.startswith("Esta noche cargará"),
                  f"mañana oscuro: avisa de que cargará, sin mandar nada: {estado(MOTIVO).state}")
        objetivo = estado("sensor.carga_valle_objetivo")
        comprobar(float(objetivo.state) == g.decision.datos["meta"] > objetivo.attributes["soc_medianoche"]
                  and objetivo.attributes["soc_medianoche"] < 40,
                  "el SOC necesario a las 08:00, por encima del que habrá a medianoche")
        solcast(date(2026, 11, 25), 0.1, 2.0)
        await avanzar(1)
        comprobar(estado(ESTADO).state == "no_hace_falta" and estado(ORDEN).state == "off",
                  "si cambia la previsión a un día de sol: no hará falta")
        solcast(date(2026, 11, 25), 0.1, 0.1)
        await avanzar(1)
        comprobar(estado(ESTADO).attributes["cubre"] == ["punta"]
                  and estado(ESTADO).attributes["precios"]["ahorro_llano"] < 0.03,
                  "con los precios de ejemplo cubre solo la Punta, y enseña las cuentas")
        for periodo in ("valle", "llano", "punta"):
            fuente(f"precio_{periodo}", 0.15, unit_of_measurement="EUR/kWh")
        await avanzar(1)
        comprobar(estado(ESTADO).state == "no_hace_falta" and "no compensa" in estado(MOTIVO).state
                  and estado(ESTADO).attributes["cubre"] == [],
                  "si se cambia a una tarifa plana en los ayudantes, deja de cargar sin tocar nada más")
        fuente("precio_punta", "unavailable")
        await avanzar(1)
        comprobar(estado(ESTADO).state == "cargara" and estado(ESTADO).attributes["cubre"] == ["punta"]
                  and estado(ESTADO).attributes["precios"] is None,
                  "si un precio no está disponible, vuelve a cubrir solo la Punta")
        for periodo, precio in precios.items():
            fuente(f"precio_{periodo}", precio, unit_of_measurement="EUR/kWh")
        await avanzar(1)

        print("\n  · guarda en disco al cambiar algo, aunque decida sin parar")
        # El almacén aplaza la escritura mientras le lleguen peticiones: si se
        # pidiera en cada vuelta, solo escribiría al parar Home Assistant.
        fichero = directorio / ".storage" / DOMINIO
        fuente("minimo_4", 25.0, unit_of_measurement="%")
        for _ in range(10):  # un segundo de vueltas, más seguidas que el retraso
            await avanzar(1)
            await asyncio.sleep(0.1)
        guardado = json.loads(fichero.read_text("utf-8"))["data"] if fichero.exists() else {}
        comprobar(guardado.get("minimos", [None] * 6)[3] == 25.0,
                  "escribe al poco de cambiar un SOC mínimo, sin esperar a parar Home Assistant")
        fuente("minimo_4", float(MINIMOS[3]), unit_of_measurement="%")
        await avanzar(1)

        print("\n  · de madrugada, en simulación")
        # Pasada la medianoche, el sensor de hoy aún trae el día anterior y la
        # previsión del día sale del de mañana. Al historial aún le falta la
        # última hora de ayer.
        falta.add((date(2026, 11, 25), 23))
        await a_las("00:02", "2026-11-26")
        comprobar(estado(ESTADO).state == "esperando" and g.aprendido_hasta == "2026-11-24" and len(llamadas) == 2,
                  "a las 00:02 espera para decidir; a ayer le falta su última hora y aún no se aprende")
        falta.clear()
        await avanzar(2)
        comprobar(g.aprendido_hasta == "2026-11-25" and len(llamadas) == 3 and g.perfiles["laborable"].dias == 20
                  and g.dias_tarifa["2026-11-25"] is True,
                  "a las 00:04, ya completo, aprende ayer como laborable (lo dijo el sensor de tarifa)")
        await avanzar(1)
        consigna = g.decision.consigna
        comprobar(estado(ESTADO).state == "cargando" and estado(ORDEN).state == "on"
                  and estado(ESTADO).attributes["simulacion"] is True and consigna > 40
                  and estado(MOTIVO).state.startswith(f"Cargando desde la red hasta el {consigna} %"),
                  f"a las 00:05 decide cargar: {estado(MOTIVO).state}")
        importacion = estado("sensor.carga_valle_importacion_prevista")
        comprobar(float(importacion.state) > 0.5 and importacion.attributes["punta_con_carga"] <= plan.TOLERANCIA
                  and float(estado("sensor.carga_valle_energia").state) > 0,
                  "sin cargar importaría en Punta; cargando, no; y dice cuánta red pide la carga")
        comprobar(ordenes == [] and estado(OBJETIVO).state == "100.0" and estado(INTERRUPTOR).state == "off",
                  "pero en simulación no toca nada")

        print("\n  · con Control: objetivo, encendido y nunca apagar")
        await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.carga_valle_control"}, blocking=True)
        await hass.async_block_till_done()
        comprobar(ordenes == [("set_value", OBJETIVO, float(consigna)), ("turn_on", INTERRUPTOR, None)]
                  and estado(OBJETIVO).state == str(float(consigna)) and estado(INTERRUPTOR).state == "on",
                  f"al encender Control escribe el objetivo ({consigna} %) y después enciende la carga")
        soc(consigna - 5)
        await avanzar(10)
        comprobar(len(ordenes) == 2 and estado(ESTADO).state == "cargando", "mientras carga no manda nada más")
        # Lo de la casa la para al llegar (la automatización de la carga).
        soc(consigna)
        fuente("interruptor_carga", "off")
        await hass.async_block_till_done()
        await avanzar(30)
        comprobar(estado(ESTADO).state == "cargada" and len(ordenes) == 2
                  and estado(MOTIVO).state.startswith("Cargada a las 00:"),
                  "cuando la casa la para al llegar: «Cargada», y no la vuelve a encender")

        print("\n  · si algo la apaga antes de llegar")
        soc(40)
        solcast(date(2026, 11, 27), 0.1, 0.1)
        await a_las("00:04", "2026-11-27")
        comprobar(g.aprendido_hasta == "2026-11-26" and estado(ESTADO).state == "esperando", "otra noche")
        n = len(ordenes)
        await avanzar(1)
        comprobar(estado(INTERRUPTOR).state == "on" and g.encendidos == 1 and ordenes[-1][0] == "turn_on",
                  "a las 00:05 la enciende")
        fuente("interruptor_carga", "off")  # alguien la para
        await hass.async_block_till_done()
        await avanzar(3)
        comprobar(len(ordenes) == n + 2 and estado(INTERRUPTOR).state == "off", "no la vuelve a encender enseguida")
        await avanzar(2)
        comprobar(len(ordenes) == n + 3 and ordenes[-1] == ("turn_on", INTERRUPTOR, None) and g.encendidos == 2,
                  "a los 5 minutos lo intenta otra vez (el objetivo ya estaba puesto)")
        for _ in range(2):
            fuente("interruptor_carga", "off")
            await hass.async_block_till_done()
            await avanzar(5)
        avisos = [m for m in registros.mensajes if "ya no se vuelve a encender" in m]
        comprobar(len(ordenes) == n + 4 and g.encendidos == 3 and estado(INTERRUPTOR).state == "off"
                  and len(avisos) == 1 and estado(ESTADO).attributes["encendidos_esta_noche"] == 3,
                  "a la tercera lo deja por esa noche y avisa una vez en el registro")
        fuente("interruptor_carga", "on")
        await a_las("08:00", "2026-11-27")
        await avanzar(5)
        comprobar(all(orden[0] != "turn_off" for orden in ordenes) and estado(ORDEN).state == "off"
                  and estado(INTERRUPTOR).state == "on",
                  "al acabar el Valle deja de pedir carga, pero nunca apaga nada")

        print("\n  · vuelta a simulación")
        await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.carga_valle_control"}, blocking=True)
        fuente("interruptor_carga", "off")
        solcast(date(2026, 11, 30), 0.1, 0.1)
        n = len(ordenes)
        await a_las("00:04", "2026-11-30")
        await avanzar(1)
        comprobar(len(ordenes) == n and estado(ORDEN).state == "on" and estado(ESTADO).attributes["simulacion"] is True,
                  "con Control apagado vuelve a simular sin mandar nada")
        comprobar(g.aprendido_hasta == "2026-11-29" and g.perfiles["valle"].dias == 10
                  and g.dias_tarifa["2026-11-27"] is True and "2026-11-28" not in g.dias_tarifa,
                  "y ha aprendido el fin de semana (por el calendario: no lo vio)")

        print("\n  · ajustes, Configurar y recarga")
        await hass.services.async_call(
            "number", "set_value", {"entity_id": "number.carga_valle_prudencia", "value": 0}, blocking=True
        )
        await hass.services.async_call(
            "number", "set_value", {"entity_id": "number.carga_valle_margen_prevision", "value": 20}, blocking=True
        )
        await hass.async_block_till_done()
        media = sum(g.perfiles["laborable"].prevision(0.0)[8:])
        comprobar(entrada.options["prudencia"] == 0.0 and entrada.options["margen_prevision"] == 20.0
                  and entrada.state is ConfigEntryState.LOADED and g.ajustes().margen_prevision == 20.0
                  and casi(float(estado("sensor.carga_valle_consumo_casa").state), media, 0.01),
                  "los ajustes se cambian desde sus entidades, sin recargar (prudencia 0: el consumo medio)")
        aprendido = g.perfiles["laborable"].a_dict()
        n = len(llamadas)
        # Una entrada de antes de los precios: Configurar los sugiere.
        claves_precio = {f"precio_{p}" for p in precios}
        hass.config_entries.async_update_entry(
            entrada, options={k: v for k, v in entrada.options.items() if k not in claves_precio}
        )
        flujo = await hass.config_entries.options.async_init(entrada.entry_id)
        sugeridos = {str(k): (k.description or {}).get("suggested_value") for k in flujo["data_schema"].schema}
        comprobar(all(sugeridos.get(k) == FUENTES[k] for k in claves_precio),
                  "en una entrada sin precios, Configurar los sale sugeridos")
        flujo_viejo = await hass.config_entries.options.async_init(entrada.entry_id)  # (se abandona)
        hass.config_entries.options.async_abort(flujo_viejo["flow_id"])
        hass.config_entries.async_update_entry(
            entrada,
            options={k: v for k, v in entrada.options.items()
                     if k not in ("celda_maxima", "corriente_bateria", "tension_llena", "aviso_entidades", "soc_propio")},
        )
        flujo_viejo = await hass.config_entries.options.async_init(entrada.entry_id)
        sugeridos = {str(k): (k.description or {}).get("suggested_value") for k in flujo_viejo["data_schema"].schema}
        comprobar(sugeridos.get("celda_maxima") == FUENTES["celda_maxima"]
                  and sugeridos.get("corriente_bateria") == FUENTES["corriente_bateria"],
                  "en una entrada de antes de vigilar la batería, Configurar sugiere la celda y la corriente")
        comprobar(sugeridos.get("soc_propio") == FUENTES["soc_propio"], "y el SOC propio, si existe")
        hass.config_entries.options.async_abort(flujo_viejo["flow_id"])
        nuevas = {k: v for k, v in datos.items() if k != "tarifa_manana"}
        r = await hass.config_entries.options.async_configure(flujo["flow_id"], nuevas)
        await hass.async_block_till_done(wait_background_tasks=True)
        entrada = hass.config_entries.async_entries(DOMINIO)[0]
        comprobar(r["type"] == "create_entry" and "tarifa_manana" not in entrada.options
                  and entrada.options["prudencia"] == 0.0 and entrada.options["margen_prevision"] == 20.0,
                  "Configurar cambia las entidades y conserva los ajustes")
        comprobar(entrada.state is ConfigEntryState.LOADED and gestor() is not g
                  and gestor().perfiles["laborable"].a_dict() == aprendido
                  and gestor().aprendido_hasta == "2026-11-29" and len(llamadas) == n,
                  "tras recargar sigue lo aprendido, sin volver a leer el historial")
        await a_las("20:00", "2026-12-04")
        comprobar(estado(ESTADO).state == "dia_valle" and "Mañana" in estado(MOTIVO).state,
                  "sin sensor para mañana, sale del calendario: el viernes, mañana es Valle entero")

        from custom_components.carga_valle.diagnostics import async_get_config_entry_diagnostics

        diagnostico = await async_get_config_entry_diagnostics(hass, entrada)
        comprobar(bool(json.dumps(diagnostico)) and diagnostico["decision"]["estado"] in plan.ESTADOS
                  and diagnostico["fuentes"]["soc"] == "40" and diagnostico["opciones"]["potencia_red"] == 4.0,
                  "el diagnóstico se genera y es serializable")

        print("\n  · un día sin estadísticas del consumo")
        falta.update((date(2026, 12, 4), hora) for hora in range(24))
        n = len(llamadas)
        await a_las("00:30", "2026-12-05")
        await avanzar(4)
        sin_datos = [m for m in registros.mensajes if "no tiene estadísticas horarias" in m]
        comprobar(len(sin_datos) == 1 and "2026-12-04" in sin_datos[0] and len(llamadas) == n + 3
                  and gestor().aprendido_hasta == "2026-12-03",
                  "avisa una vez en el registro y sigue intentándolo cada 2 minutos hasta la 01:00")

        print("\n  · la batería por dentro: última carga completa y deriva")
        llena_historial = datetime(2026, 12, 2, 12, tzinfo=ZoneInfo("UTC"))
        maximos.update({llena_historial: 3.47, llena_historial + timedelta(hours=20): 3.43,
                        datetime(2026, 11, 20, 12, tzinfo=ZoneInfo("UTC")): 3.50})
        soc(60)
        await hass.config_entries.async_reload(entrada.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        entrada = hass.config_entries.async_entries(DOMINIO)[0]
        dias = (reloj.t - llena_historial).total_seconds() / 86400
        comprobar(gestor().ultima_llena == llena_historial
                  and estado("sensor.carga_valle_ultima_carga_completa").state == llena_historial.isoformat()
                  and casi(float(estado("sensor.carga_valle_dias_sin_carga_completa").state), dias, 0.01),
                  f"sin carga completa apuntada, saca la última del historial (la celda pasó de 3,44 V): "
                  f"hace {dias:.2f} días")
        estimado = estado("sensor.carga_valle_soc_estimado")
        comprobar(casi(float(estimado.state), 60 - 2.5 * dias, 0.06) and estimado.attributes["soc_bms"] == 60
                  and casi(float(estado("sensor.carga_valle_margen_soc").state), 1.25 * dias, 0.06)
                  and estimado.attributes["minimo"] < float(estimado.state) < estimado.attributes["maximo"] <= 60,
                  "SOC estimado: el del BMS menos 2,5 puntos por día, con un margen de la mitad")
        fuente("celda_maxima", 3.45, unit_of_measurement="V")
        await hass.async_block_till_done()
        llena = reloj.t
        await avanzar(1)
        comprobar(gestor().ultima_llena == llena and estado("sensor.carga_valle_dias_sin_carga_completa").state == "0.0"
                  and estado("sensor.carga_valle_soc_estimado").state == "60.0",
                  "la celda más alta un minuto en 3,45 V: llena; la deriva vuelve a 0")
        fuente("celda_maxima", 3.32, unit_of_measurement="V")
        await avanzar(1)

        print("\n  · carga de corrección y comprobación de que carga")
        solcast(date(2026, 12, 7), 0.1, 0.1)
        await a_las("20:00", "2026-12-07")
        await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.carga_valle_control"}, blocking=True)
        await hass.async_block_till_done()
        CORRECCION, SIN_ARRANCAR = "binary_sensor.carga_valle_carga_correccion", "binary_sensor.carga_valle_carga_sin_arrancar"
        comprobar(estado(ESTADO).state == "cargara" and "corrección" in estado(MOTIVO).state
                  and estado(CORRECCION).state == "off" and estado(CORRECCION).attributes["prevista"] is True,
                  f"de día avisa de que esta noche toca: {estado(MOTIVO).state}")
        fuente("anula_carga", "on", friendly_name="Apagar la carga según la previsión")
        await avanzar(1)
        comprobar(estado(MOTIVO).state.startswith("Ojo: «Apagar la carga según la previsión» está encendido"),
                  "si el interruptor que puede apagar la carga está encendido, lo dice")
        fuente("anula_carga", "off", friendly_name="Apagar la carga según la previsión")
        fuente("estado_inversor", "standby", friendly_name="Estado del inversor")
        await avanzar(1)
        comprobar(estado(MOTIVO).state.startswith("Ojo: el inversor está en «standby» y así no carga desde la red"),
                  "de día, si el inversor está en standby y esta noche toca cargar, lo dice")
        fuente("estado_inversor", "ok", friendly_name="Estado del inversor")
        await avanzar(1)
        comprobar("standby" not in estado(MOTIVO).state, "en cuanto sale del standby, deja de decirlo")
        fuente("corriente_bateria", -0.5, unit_of_measurement="A")
        solcast(date(2026, 12, 8), 0.1, 0.1)
        n = len(ordenes)
        await a_las("00:04", "2026-12-08")
        await avanzar(1)
        comprobar(estado(ESTADO).state == "cargando" and estado(CORRECCION).state == "on"
                  and ordenes[n:] == [("set_value", OBJETIVO, 100.0), ("turn_on", INTERRUPTOR, None)],
                  f"a las 00:05 de tres días después: objetivo 100 % y carga encendida: {estado(MOTIVO).state}")
        await avanzar(4)
        comprobar(estado(SIN_ARRANCAR).state == "off" and avisos_notify == [],
                  "a los 4 minutos sin cargar aún no avisa")
        await avanzar(1)
        comprobar(estado(SIN_ARRANCAR).state == "on" and len(avisos_notify) == 1
                  and avisos_notify[0]["entity_id"] == "notify.telegram_prueba"
                  and "no arranca" in avisos_notify[0]["title"]
                  and "-0,5 A" in avisos_notify[0]["message"] and "SOC del BMS: 60 %" in avisos_notify[0]["message"]
                  and "Carga de red del inversor: on" in avisos_notify[0]["message"]
                  and "se pueden importar 4,00 kW" in avisos_notify[0]["message"],
                  "a los 5 minutos avisa por notify, con la corriente, el SOC y las entidades elegidas")
        fuente("corriente_bateria", 25.0, unit_of_measurement="A")
        await avanzar(1)
        comprobar(estado(SIN_ARRANCAR).state == "off", "en cuanto carga, se quita el problema")
        fuente("corriente_bateria", 0.0, unit_of_measurement="A")
        await avanzar(6)
        comprobar(estado(SIN_ARRANCAR).state == "on" and len(avisos_notify) == 1,
                  "si se para a medias vuelve el problema, pero no repite el aviso esa noche")
        fuente("consumo", 3900, unit_of_measurement="W")
        await avanzar(1)
        comprobar(estado(SIN_ARRANCAR).state == "off" and estado(SIN_ARRANCAR).attributes["limitada_por_casa"] is True,
                  "si la casa se come lo que se puede importar, no es que no arranque")
        await avanzar(15)
        comprobar(estado(SIN_ARRANCAR).state == "off" and len(avisos_notify) == 1
                  and "La casa gasta 3,9 kW de 4 kW: no se llenará esta noche" in estado(MOTIVO).state,
                  f"ni avisa por ello, y con la media de 15 minutos el motivo lo explica: {estado(MOTIVO).state}")
        fuente("estado_inversor", "Standby", friendly_name="Estado del inversor")
        await avanzar(5)  # se ve en la primera vuelta y espera 5 minutos desde ahí
        comprobar(estado(SIN_ARRANCAR).state == "off" and estado(SIN_ARRANCAR).attributes["inversor_parado"] == "Standby"
                  and len(avisos_notify) == 1, "con el inversor en standby espera lo mismo antes de avisar")
        await avanzar(1)
        comprobar(estado(SIN_ARRANCAR).state == "on" and estado(SIN_ARRANCAR).attributes["limitada_por_casa"] is False
                  and len(avisos_notify) == 2 and "«Standby»" in avisos_notify[1]["title"]
                  and "«Estado del inversor» está en «Standby»" in avisos_notify[1]["message"]
                  and "Ojo: el inversor está en «Standby»" in estado(ESTADO).attributes["motivo"],
                  "en standby avisa aunque la casa gaste mucho y ya se hubiera avisado esa noche: es otra causa")
        await avanzar(10)
        comprobar(len(avisos_notify) == 2, "y no repite el aviso del standby")
        fuente("estado_inversor", "ok", friendly_name="Estado del inversor")
        fuente("consumo", 500, unit_of_measurement="W")
        fuente("corriente_bateria", 25.0, unit_of_measurement="A")
        soc(97)
        fuente("celda_maxima", 3.46, unit_of_measurement="V")
        await avanzar(2)
        comprobar(estado(ESTADO).state == "cargada" and estado(CORRECCION).state == "off"
                  and estado(SIN_ARRANCAR).state == "off" and estado("sensor.carga_valle_dias_sin_carga_completa").state == "0.0",
                  "al llenarse, la carga de corrección se da por hecha")
        fuente("celda_maxima", 3.32, unit_of_measurement="V")
        fuente("interruptor_carga", "off")
        await hass.async_block_till_done()

        print("\n  · llena en flotación (el BMS pide menos voltaje)")
        g = gestor()
        antes_llena = g.ultima_llena
        soc(99)
        fuente("celda_maxima", 3.38, unit_of_measurement="V")
        fuente("corriente_bateria", 0.4, unit_of_measurement="A")
        await avanzar(35)
        comprobar(g.ultima_llena == antes_llena, "con la carga apagada no se mira")
        fuente("interruptor_carga", "on")
        fuente("corriente_bateria", 8.0, unit_of_measurement="A")
        await avanzar(35)
        comprobar(g.ultima_llena == antes_llena, "si aún entra corriente, no está llena")
        fuente("corriente_bateria", 0.4, unit_of_measurement="A")
        fuente("celda_maxima", 3.33, unit_of_measurement="V")
        await avanzar(35)
        comprobar(g.ultima_llena == antes_llena, "si no entra corriente porque no se le da (celda baja), tampoco")
        fuente("celda_maxima", 3.38, unit_of_measurement="V")
        await avanzar(25)
        comprobar(g.ultima_llena == antes_llena, "a los 25 minutos aún espera")
        await avanzar(10)
        comprobar(g.ultima_llena > antes_llena and float(estado("sensor.carga_valle_dias_sin_carga_completa").state) < 0.05,
                  "a los 30 minutos casi sin corriente, la da por llena")
        g.ultima_llena = antes_llena
        fuente("celda_maxima", 3.32, unit_of_measurement="V")
        fuente("interruptor_carga", "off")
        await hass.async_block_till_done()

        print("\n  · la consigna, en la escala del BMS")
        soc(40)
        fuente("corriente_bateria", 20.0, unit_of_measurement="A")
        solcast(date(2026, 12, 9), 0.1, 0.1)
        await a_las("00:05", "2026-12-09")
        d = gestor().decision
        comprobar(d.cargar and not d.correccion and casi(d.datos["deriva"], 2.5 * d.datos["dias_sin_llenar"], 0.06)
                  and "del BMS (unos" in d.motivo and ordenes[-1] == ("turn_on", INTERRUPTOR, None),
                  f"un día después: simula con el SOC estimado y escribe la consigna en la del BMS: {d.motivo}")
        g2 = gestor()
        g2.opciones["carga_negativa"] = True
        fuente("corriente_bateria", -20.0, unit_of_measurement="A")
        comprobar(g2._corriente() == 20.0, "con «la corriente es negativa al cargar», se le da la vuelta")
        g2.opciones["carga_negativa"] = False
        await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.carga_valle_control"}, blocking=True)

        print("\n  · la batería vacía: la deriva vuelve a contar desde ahí")
        g3 = gestor()
        dias_antes, deriva_antes, _ = g3.estimacion()
        soc(0)
        await avanzar(1)
        vacia = gestor()._vacia_desde
        await avanzar(1)
        dias, deriva, _ = g3.estimacion()
        comprobar(g3.ultima_vacia == vacia and deriva_antes > 1 and deriva < 0.1 and dias > dias_antes
                  and estado("sensor.carga_valle_soc_estimado").attributes["ultima_vacia"] == g3.ultima_vacia.isoformat(),
                  f"el BMS un minuto a 0 %: apunta el vaciado y la deriva vuelve a 0 ({deriva_antes:.1f} → "
                  f"{deriva:.2f}), pero los días sin llenarse siguen contando")
        soc(30)
        await avanzar(60 * 24)
        dias2, deriva2, _ = g3.estimacion()
        comprobar(casi(deriva2, 2.5, 0.05) and dias2 > dias + 0.99,
                  f"un día después, 2,5 puntos de deriva desde el vaciado ({deriva2:.2f})")
        ultima = g3.ultima_vacia
        g3.ultima_vacia, g3._buscada_vacia = None, False
        hora_vacia = datetime(2026, 12, 9, 20, tzinfo=ZoneInfo("UTC"))
        minimos_soc.update({hora_vacia: 0.0, hora_vacia - timedelta(hours=3): 4.0})
        await g3._async_buscar_vacia()
        comprobar(g3.ultima_vacia == hora_vacia + timedelta(hours=1),
                  "sin vaciado apuntado, saca el último del historial (el final de la hora en que el BMS marcó 0 %)")
        g3.ultima_vacia = ultima

        print("\n  · el SOC propio: la deriva, medida")
        ESTIMADO = "sensor.carga_valle_soc_estimado"

        def medido():
            e = estado(ESTIMADO)
            return float(e.state), e.attributes["deriva"], e.attributes["origen_deriva"]

        g4 = gestor()
        comprobar(medido()[2] == "por_dias" and g4.medida is None, "sin dato del SOC propio, por días como antes")
        soc(37)
        fuente("soc_propio", 25.0, unit_of_measurement="%")
        await avanzar(1)
        comprobar(medido() == (25.0, 12.0, "medida") and estado("sensor.carga_valle_margen_soc").state == "2.0"
                  and casi(g4.decision.datos["deriva"], 12.0) and casi(g4.decision.datos["soc_estimado"], 25.0),
                  "con él, la deriva es lo que los separa (37 − 25 = 12), y se decide con ella")
        soc(25)
        await avanzar(1)
        comprobar(medido() == (25.0, 0.0, "medida") and g4.medida[0] == 0.0,
                  "se corrige el SOC del BMS a 25: la deriva pasa a 0 y el SOC estimado no se mueve")
        soc(28)
        await avanzar(1)
        hass.states.async_set(FUENTES["soc_propio"], "unavailable")
        await avanzar(60 * 24)
        real, deriva4, origen = medido()
        comprobar(origen == "por_dias" and casi(deriva4, 3 + 2.5, 0.11) and casi(real, 28 - 5.5, 0.11)
                  and casi(float(estado("sensor.carga_valle_margen_soc").state), 2 + 1.25, 0.11),
                  f"si falta un día, sigue por días desde lo último medido, no desde el último vaciado ({deriva4})")
        soc(50)
        fuente("soc_propio", 51.5, unit_of_measurement="%")
        await avanzar(1)
        comprobar(medido() == (50.0, 0.0, "medida"), "si el propio marca algo más que el BMS, manda el BMS")
        fuente("soc_propio", 80.0, unit_of_measurement="%")
        await avanzar(1)
        comprobar(medido()[2] == "por_dias" and medido()[1] < 0.1, "si marca mucho más, no es creíble y no se usa")
        soc(50)
        fuente("soc_propio", 42.0, unit_of_measurement="%")
        await avanzar(1)
        apuntada = g4.medida
        await avanzar(30)
        comprobar(g4.medida == apuntada, "sin cambios, no reescribe la medida cada minuto (el disco se aplazaría)")
        await avanzar(31)
        comprobar(g4.medida[0] == 8.0 and g4.medida[1] > apuntada[1], "a la hora, la refresca")
        apuntada = g4.medida
        await hass.config_entries.async_reload(entrada.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        entrada = hass.config_entries.async_entries(DOMINIO)[0]
        comprobar(gestor().medida == apuntada, "la última medida sobrevive a un reinicio")
        gestor().ultima_llena = reloj.t + timedelta(minutes=1)
        hass.states.async_set(FUENTES["soc_propio"], "unknown")
        await avanzar(2)
        comprobar(medido()[1] < 0.1, "si se llena después de la última medida, por días cuenta desde que se llenó")
        gestor().ultima_llena = reloj.t

        ultimo = gestor()
        comprobar(await hass.config_entries.async_unload(entrada.entry_id), "la entrada se descarga")
        guardado = json.loads((directorio / ".storage" / DOMINIO).read_text("utf-8"))["data"]
        comprobar(guardado["aprendido_hasta"] == ultimo.aprendido_hasta
                  and guardado["perfiles"]["laborable"] == ultimo.perfiles["laborable"].a_dict()
                  and guardado["dias_tarifa"]["2026-11-25"] is True and guardado["minimos"] == list(MINIMOS)
                  and guardado["ultima_llena"] == ultimo.ultima_llena.isoformat()
                  and guardado["ultima_vacia"] == ultimo.ultima_vacia.isoformat(),
                  "al descargar deja en disco lo aprendido, los últimos SOC mínimos, la última carga completa "
                  "y el último vaciado")
        propios = [m for m in registros.mensajes
                   if DOMINIO in m and "not been tested" not in m and "ya no se vuelve a encender" not in m
                   and "no tiene estadísticas horarias" not in m
                   and "no arranca" not in m and "se ha parado" not in m and "puede apagar la carga" not in m
                   and "no carga" not in m]
        comprobar(not propios, f"sin otros avisos ni errores de la integración en el log {propios[:3]}")
    finally:
        await hass.async_stop(force=True)
        logging.getLogger().removeHandler(registros)


async def _historial(directorio: Path) -> None:
    """`leer_consumo` de verdad, contra un recorder con su SQLite."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics
    from homeassistant.helpers.recorder import async_initialize_recorder, get_instance
    from homeassistant.setup import async_setup_component

    from custom_components.carga_valle.gestor import leer_consumo

    hass = await _arrancar_hass(directorio)
    try:
        inicio = datetime(2026, 11, 18, tzinfo=MADRID)
        fin = inicio + timedelta(days=1)
        comprobar(await leer_consumo(hass, "sensor.consumo", inicio, fin) is None, "sin recorder no hay historial")
        # Como en el arranque de HA; la base de datos, en un fichero del
        # directorio temporal (en memoria no la admite).
        async_initialize_recorder(hass)
        assert await async_setup_component(hass, "recorder", {"recorder": {}})
        await hass.async_block_till_done()
        await get_instance(hass).async_block_till_done()
        metadatos = {
            "has_sum": False,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "name": None,
            "source": "recorder",
            "statistic_id": "sensor.consumo",
            "unit_class": "power",
            "unit_of_measurement": "W",
        }
        filas = [
            {"start": inicio + timedelta(hours=h), "mean": 200.0 + 10 * h, "min": 0.0, "max": 900.0}
            for h in range(24)
            if h != 5  # una hora sin estadística
        ]
        async_import_statistics(hass, metadatos, filas)
        # La importación va a la cola del recorder: a veces tarda una vuelta más.
        for _ in range(20):
            await hass.async_block_till_done()
            await get_instance(hass).async_block_till_done()
            if horas := await leer_consumo(hass, "sensor.consumo", inicio, fin):
                break
            await asyncio.sleep(0.1)
        locales = {dt.astimezone(MADRID).hour: kwh for dt, kwh in (horas or {}).items()}
        comprobar(len(locales) == 23 and casi(locales[0], 0.2) and casi(locales[23], 0.43) and 5 not in locales,
                  "lee la potencia media de cada hora del recorder, en kW: los kWh de esa hora")
        comprobar(await leer_consumo(hass, "sensor.otro", inicio, fin) == {}, "una entidad sin estadísticas: nada")
    finally:
        await hass.async_stop(force=True)


def test_home_assistant() -> None:
    try:
        import homeassistant  # noqa: F401
    except ImportError:
        print("\nHome Assistant no instalado: se saltan las pruebas de integración")
        return

    print("\nHistorial del recorder")
    directorio = Path(tempfile.mkdtemp(prefix="carga_valle_historial_"))
    try:
        asyncio.run(_historial(directorio))
    finally:
        shutil.rmtree(directorio, ignore_errors=True)

    print("\nIntegración en un Home Assistant real")
    directorio = Path(tempfile.mkdtemp(prefix="carga_valle_"))
    try:
        (directorio / "custom_components").mkdir()
        (directorio / "custom_components" / DOMINIO).symlink_to(BASE)
        asyncio.run(_recorrido(directorio))
    finally:
        shutil.rmtree(directorio, ignore_errors=True)


if __name__ == "__main__":
    test_ficheros()
    test_plan()
    test_solcast()
    test_home_assistant()
    print()
    if fallos:
        print(f"{len(fallos)} FALLOS:")
        for f in fallos:
            print(f"  - {f}")
    else:
        print("Todo OK")
    # os._exit y no sys.exit: con el HA y el Python del venv, el intérprete
    # da un segfault al cerrarse si hay alguna entrada de configuración
    # cargada (lo mismo pasa en las demás integraciones).
    sys.stdout.flush()
    sys.stderr.flush()
    import os

    os._exit(1 if fallos else 0)
