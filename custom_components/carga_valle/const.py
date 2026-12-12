"""Constantes de Carga Valle."""
from __future__ import annotations

from datetime import time, timedelta

DOMAIN = "carga_valle"

# ── Entidades de origen (opciones de la entrada; se cambian en Configurar) ──
CONF_SOC = "soc"
CONF_CONSUMO = "consumo"
# ¿Hoy / mañana son días con Punta y Llano? (on: sí; off: Valle las 24 h).
CONF_TARIFA_HOY = "tarifa_hoy"
CONF_TARIFA_MANANA = "tarifa_manana"
CONF_PREVISION_HOY = "prevision_hoy"
CONF_PREVISION_MANANA = "prevision_manana"
# Lo único que toca con «Control» encendido: el SOC hasta el que cargar y el
# interruptor que pone en marcha la carga desde la red.
CONF_OBJETIVO_CARGA = "objetivo_carga"
CONF_INTERRUPTOR_CARGA = "interruptor_carga"
# SOC mínimo de cada tramo del inversor en un día con periodos y en un día
# de Valle entero.
CONF_MINIMOS = ("minimo_1", "minimo_2", "minimo_3", "minimo_4", "minimo_5", "minimo_6")
CONF_MINIMO_VALLE = "minimo_valle"
# Precios de la tarifa (€/kWh), opcionales: deciden si se cubre solo la
# Punta, también el Llano o nada (docs/DECISIONES.md §3).
CONF_PRECIO_VALLE = "precio_valle"
CONF_PRECIO_LLANO = "precio_llano"
CONF_PRECIO_PUNTA = "precio_punta"
CONF_PRECIO_EXCEDENTES = "precio_excedentes"
CONF_PRECIOS = (CONF_PRECIO_VALLE, CONF_PRECIO_LLANO, CONF_PRECIO_PUNTA, CONF_PRECIO_EXCEDENTES)
# La instalación: capacidad útil de la batería (kWh) e importación máxima (kW).
CONF_CAPACIDAD_BATERIA = "capacidad_bateria"
CONF_POTENCIA_RED = "potencia_red"

# Las entidades que no pueden repetirse entre sí.
PRINCIPALES = (
    CONF_SOC,
    CONF_CONSUMO,
    CONF_TARIFA_HOY,
    CONF_TARIFA_MANANA,
    CONF_PREVISION_HOY,
    CONF_PREVISION_MANANA,
    CONF_OBJETIVO_CARGA,
    CONF_INTERRUPTOR_CARGA,
)
FUENTES = (*PRINCIPALES, *CONF_MINIMOS, CONF_MINIMO_VALLE, *CONF_PRECIOS)

# Si existen, el formulario de alta sale relleno con estas entidades (un
# inversor Deye, Solcast y los ayudantes de la casa del autor).
SUGERIDAS = {
    CONF_SOC: "sensor.deye_battery_soc",
    CONF_CONSUMO: "sensor.deye_load_power",
    CONF_TARIFA_HOY: "binary_sensor.tarifa_dia_laborable",
    CONF_TARIFA_MANANA: "binary_sensor.tarifa_dia_laborable_manana",
    CONF_PREVISION_HOY: "sensor.solcast_pv_forecast_pronostico_hoy",
    CONF_PREVISION_MANANA: "sensor.solcast_pv_forecast_pronostico_manana",
    CONF_OBJETIVO_CARGA: "input_number.cargar_de_grid_soc",
    CONF_INTERRUPTOR_CARGA: "input_boolean.cargar_de_grid",
    **{clave: f"input_number.prog_{n}_soc" for n, clave in enumerate(CONF_MINIMOS, start=1)},
    CONF_MINIMO_VALLE: "input_number.soc_objetivo_fin_de_semana",
    **{clave: f"input_number.{clave}" for clave in CONF_PRECIOS},
}

# SOC mínimos mientras no se conozcan los de las entidades: en Valle la
# batería no descarga; en el resto, hasta el 20 %.
MINIMOS_POR_DEFECTO = (100.0, 20.0, 20.0, 20.0, 20.0, 20.0)
MINIMO_VALLE_POR_DEFECTO = 100.0

# ── Ajustes (también en las opciones; se cambian desde sus entidades sin
# recargar) ──
CONF_CONTROL = "control"
CONF_MARGEN_PREVISION = "margen_prevision"
CONF_PRUDENCIA = "prudencia"

AJUSTES_POR_DEFECTO = {
    # Apagado: solo calcula y enseña lo que haría (simulación).
    CONF_CONTROL: False,
    CONF_MARGEN_PREVISION: 15.0,
    CONF_PRUDENCIA: 1.0,
}

# (mínimo, máximo, paso, unidad) de los ajustes numéricos.
NUMEROS = {
    CONF_MARGEN_PREVISION: (0.0, 60.0, 5.0, "%"),
    CONF_PRUDENCIA: (0.0, 3.0, 0.25, None),
}

# La tarifa 2.0TD: el Valle acaba a las 08:00; se decide a las 00:05.
HORA_DECISION = time(0, 5)
FIN_VALLE = 8

# Cada cuánto se vuelve a decidir.
INTERVALO = timedelta(seconds=60)
# Tras una orden, margen para que las entidades cambien antes de repetirla.
MARGEN_ORDEN = timedelta(seconds=30)
# Si la carga se apaga antes de llegar (la automatización la rechaza o
# alguien la para), se vuelve a encender pasado este rato, y como mucho
# estas veces por noche.
REINTENTO = timedelta(minutes=5)
MAX_ENCENDIDOS = 3

# Aprendizaje del consumo (estadísticas horarias del recorder).
DIAS_SEMILLA = 28  # días que aprende al darse de alta
HORAS_MINIMAS = 20  # horas con medida para dar un día por bueno
# El día de ayer se aprende a partir de esta hora; si a la siguiente aún
# falta su última hora, se aprende con lo que haya.
APRENDER_DESDE = time(0, 1)
ESPERA_ULTIMA_HORA = time(1, 0)
REINTENTO_APRENDER = timedelta(minutes=2)
DIAS_TARIFA_GUARDADOS = 40

RETRASO_GUARDADO = 60
VERSION_ALMACEN = 1
