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
# La batería por dentro (opcionales; docs/DECISIONES.md §9): el voltaje de la
# celda más alta, para saber cuándo se ha llenado de verdad, y la corriente,
# para comprobar que la carga desde la red ha arrancado.
CONF_CELDA_MAXIMA = "celda_maxima"
# Otro SOC de la batería, de fiar (p. ej. una cuenta propia de Ah): lo que el del
# BMS se separa de él es la deriva, medida en vez de supuesta por días.
CONF_SOC_PROPIO = "soc_propio"
CONF_CORRIENTE = "corriente_bateria"
# Avisos: a quién (una entidad notify) y qué entidades enseñar en el aviso.
CONF_AVISO = "aviso"
CONF_AVISO_ENTIDADES = "aviso_entidades"
# Un interruptor de la casa que, encendido, puede apagar la carga (p. ej. el
# de apagarla según la previsión solar): solo se avisa.
CONF_ANULA_CARGA = "anula_carga"
# El estado del inversor (opcional): en standby no carga desde la red aunque
# todo lo demás esté encendido, y el aviso y el motivo lo dicen.
CONF_ESTADO_INVERSOR = "estado_inversor"
# Estados (en minúsculas) en los que el inversor no carga la batería.
ESTADOS_PARADO = ("standby", "fault")
# Números de la instalación (en el formulario, no son entidades).
CONF_TENSION_LLENA = "tension_llena"
CONF_CARGA_NEGATIVA = "carga_negativa"
CONF_CORRIENTE_MINIMA = "corriente_minima"
CONF_ESPERA_ARRANQUE = "espera_arranque"
INSTALACION_POR_DEFECTO = {
    CONF_TENSION_LLENA: 3.44,  # V: el JK pone el SOC al 100 % al llegar aquí
    CONF_CARGA_NEGATIVA: False,  # la del JK es positiva cargando; la del Deye, negativa
    CONF_CORRIENTE_MINIMA: 3.0,  # A
    CONF_ESPERA_ARRANQUE: 5.0,  # minutos
}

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
    CONF_SOC_PROPIO,
    CONF_CELDA_MAXIMA,
    CONF_CORRIENTE,
)
FUENTES = (
    *PRINCIPALES,
    *CONF_MINIMOS,
    CONF_MINIMO_VALLE,
    *CONF_PRECIOS,
    CONF_AVISO,
    CONF_ANULA_CARGA,
    CONF_ESTADO_INVERSOR,
)

# Si existen, el formulario de alta sale relleno con estas entidades (un
# inversor Deye con un JK-BMS, Solcast y los ayudantes de la casa del autor).
# El destino de los avisos no: es de cada casa.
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
    CONF_SOC_PROPIO: "sensor.bateria_soc_propio",
    CONF_CELDA_MAXIMA: "sensor.bms_1_bms_cell_voltage_max_value",
    CONF_CORRIENTE: "sensor.bms_1_bms_courant_total",
    CONF_ANULA_CARGA: "input_boolean.apagar_carga_de_grid_segun_prevision_solar",
    CONF_ESTADO_INVERSOR: "sensor.deye_overall_state",
}
# Las que salen en el aviso de que la carga no arranca, si existen.
SUGERIDAS_AVISO = (
    "switch.deye_grid_charge_enabled",
    "switch.deye_use_timer",
    "sensor.bms_1_bms_cell_voltage_min_value",
    "sensor.deye_battery_charge_limit_current",
    "sensor.deye_bms_alarm_bits",
    "sensor.deye_bms_fault_bits",
    "sensor.deye_fault",
)

# SOC mínimos mientras no se conozcan los de las entidades: en Valle la
# batería no descarga; en el resto, hasta el 20 %.
MINIMOS_POR_DEFECTO = (100.0, 20.0, 20.0, 20.0, 20.0, 20.0)
MINIMO_VALLE_POR_DEFECTO = 100.0

# ── Ajustes (también en las opciones; se cambian desde sus entidades sin
# recargar) ──
CONF_CONTROL = "control"
CONF_MARGEN_PREVISION = "margen_prevision"
CONF_PRUDENCIA = "prudencia"
# Cada cuántos días hay que llenar la batería para que el BMS corrija su SOC,
# y cuánto se desvía hacia arriba ese SOC cada día sin llenarse (puntos).
CONF_DIAS_CORRECCION = "dias_correccion"
CONF_DERIVA = "deriva_soc"
# Encendido: la carga de corrección carga desde la red solo lo justo para que
# el sol la termine de llenar, si puede; apagado, siempre la llena la red.
CONF_SOL_TERMINA = "sol_termina"

AJUSTES_POR_DEFECTO = {
    # Apagado: solo calcula y enseña lo que haría (simulación).
    CONF_CONTROL: False,
    CONF_MARGEN_PREVISION: 15.0,
    CONF_PRUDENCIA: 1.0,
    CONF_DIAS_CORRECCION: 3.0,
    CONF_DERIVA: 2.5,
    CONF_SOL_TERMINA: True,
}

# (mínimo, máximo, paso, unidad) de los ajustes numéricos.
NUMEROS = {
    CONF_MARGEN_PREVISION: (0.0, 60.0, 5.0, "%"),
    CONF_PRUDENCIA: (0.0, 3.0, 0.25, None),
    CONF_DIAS_CORRECCION: (1.0, 14.0, 1.0, "d"),
    CONF_DERIVA: (0.0, 10.0, 0.1, "%"),
}
# El margen del SOC estimado: esta parte de la deriva, arriba o abajo (la
# deriva diaria sale de pocos días de datos).
MARGEN_DERIVA = 0.5
# Con la deriva medida (`soc_propio`): el margen de esa medida, en puntos.
MARGEN_MEDIDA = 2.0
# El BMS se desvía hacia arriba: si marca estos puntos MENOS que el SOC propio (o
# más aún), uno de los dos no es de fiar y esa medida no se usa.
DESVIO_IMPOSIBLE = 5.0
# La última medida se guarda en disco solo si cambia estos puntos o pasa este rato
# (cada minuto aplazaría la escritura sin fin: docs/DECISIONES.md §6).
CAMBIO_MEDIDA = 1.0
REPASO_MEDIDA = timedelta(hours=1)
# Una carga completa: la celda más alta por encima de su umbral este rato.
CONFIRMA_LLENA = timedelta(seconds=60)
# También está llena en flotación (el BMS pide menos voltaje tras llenarse): con
# la carga de la red encendida, este SOC del BMS o más, la celda más alta como
# mucho estos voltios por debajo de su umbral y menos corriente que la mínima.
SOC_FLOTACION = 98.0
TENSION_FLOTACION = 0.08
CONFIRMA_FLOTACION = timedelta(minutes=30)
# Vacía: el SOC del BMS en 0 % (lo pone ahí con la celda más baja en su voltaje de
# vacía, y ahí también corrige su SOC) ese mismo rato.
SOC_VACIA = 0.5
# De noche, la batería carga con lo que la casa deja libre de lo que se puede
# importar: con menos de esto (kW) no se espera que cargue (no es que la carga
# no arranque), y el consumo se promedia en este rato para el motivo.
LIBRE_MINIMO = 0.5
CONSUMO_MEDIA = timedelta(minutes=15)
# Días de historial en los que buscar la última carga completa al arrancar.
DIAS_BUSCA_LLENA = 30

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
