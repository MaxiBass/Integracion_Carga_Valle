# Carga Valle

Integración de Home Assistant que decide, en la madrugada de los días con
tarifa por periodos, **hasta qué SOC cargar la batería desde la red en
Valle** para que ese día no se importe en Punta. Para casas con placas,
batería y la tarifa 2.0TD (Punta / Llano / Valle). Explica cada decisión y
empieza en simulación.

## Qué hace

A las 00:05 de cada día con periodos simula el día hora a hora con el sol
previsto (Solcast, rebajado con un margen), el consumo previsto de la casa y
el SOC mínimo de cada tramo del inversor, y busca **el SOC más bajo a las
08:00 con el que no se importa en Punta**.

- Si la batería ya llega sin cargar, no hace nada.
- Si no llega, pide cargar desde la red hasta la **consigna**: ese SOC más lo
  que la batería perderá parada hasta las 08:00.
- Si esa noche no da tiempo a llegar, carga lo que quepa y lo dice.

Normalmente solo cubre la Punta. Pasar energía de la red por la batería
pierde en torno a un 15–20 %, así que cargar en Valle para no comprar en
Llano casi no compensa; para no comprar en Punta, sí. Cargar de más también
cuesta: si luego hace sol, ese sol se exporta en vez de guardarse.

Si se le dan los **precios** de la tarifa (Valle, Llano, Punta y
excedentes), lo decide con ellos: cubre un periodo si lo que se ahorra el
día que la carga hace falta supera lo que se pierde el día que sobra. Así,
si cambian los precios, se ajusta sola: con un Valle muy barato cubre
también el Llano, y con una tarifa casi plana deja de cargar. Las cuentas,
en [docs/DECISIONES.md](docs/DECISIONES.md) §3.

Los días de Valle entero (sábados, domingos y festivos nacionales de fecha
fija) no carga. De día enseña lo que hará esa noche con la previsión de ese
momento.

**El SOC del BMS no es de fiar del todo.** Si se le da el voltaje de la celda
más alta, apunta cuándo se llena la batería de verdad y descuenta lo que el
SOC del BMS se desvía cada día sin llenarse. Con eso decide en la escala real,
y si hace demasiados días que no se llena (3 por defecto) y el sol no lo va a
hacer, pide una **carga de corrección** hasta llenarla para que el BMS
corrija su SOC. Si se le da la corriente de la batería, comprueba que la carga
desde la red arranca de verdad y avisa si no. Detalles en
[docs/DECISIONES.md](docs/DECISIONES.md) §9.

## El consumo previsto

Lo aprende solo, hora a hora, de las estadísticas del recorder: al darse de
alta, de las cuatro últimas semanas; después, cada madrugada, del día
anterior. Los días con periodos van en un perfil y los de Valle entero en
otro.

La previsión de cada hora es la **media más una desviación típica**
(ajuste «Prudencia», 1 por defecto). La media sola se queda corta muchos
días, y el día que se queda muy corta es justo el que acaba importando en
Punta. Con prudencia 0 se usa la media.

## Simulación primero

Recién instalada **no toca nada**: el interruptor «Control» está apagado y
la integración solo calcula. `binary_sensor.carga_valle_orden` dice si
mandaría cargar y `sensor.carga_valle_motivo`, por qué. Compáralo unas
noches con lo que hace tu casa y, cuando te convenza, enciende «Control».

Con «Control» encendido, cuando toca cargar:

1. Escribe la consigna en el ayudante del objetivo de la carga.
2. Enciende el interruptor que pone en marcha la carga desde la red.

**Nunca apaga nada.** Parar la carga (al llegar al objetivo, si sale el sol
o al acabar el Valle) es cosa de lo que tengas detrás de ese interruptor,
por ejemplo una automatización. Si la carga se apaga antes de llegar, lo
vuelve a intentar pasados 5 minutos, como mucho tres veces por noche, y deja
un aviso en el registro. Mientras carga, solo sube el objetivo si el cálculo
pide más; nunca lo baja. Apagar «Control» no para una carga en
marcha.

## Entidades

| Entidad | Qué es |
|---|---|
| `sensor.carga_valle_estado` | Esperando / Cargará esta noche / Cargando / Cargada / No hace falta / Día de Valle / Sin datos. En los atributos, qué periodos cubre y las cuentas de los precios |
| `sensor.carga_valle_motivo` | La explicación, en una frase |
| `binary_sensor.carga_valle_orden` | Lo que manda (o mandaría): cargar desde la red |
| `sensor.carga_valle_objetivo` | SOC necesario a las 08:00. En los atributos, la consigna, el SOC previsto sin cargar y el más alto al que se llega esa noche |
| `sensor.carga_valle_energia` | kWh de red que pide la carga |
| `sensor.carga_valle_importacion_prevista` | kWh que se importarían en Punta sin cargar. En los atributos, con carga, el Llano y el sol y el consumo previstos |
| `sensor.carga_valle_consumo_casa` | Consumo previsto de 08 a 24 h en un día con periodos. En los atributos, los perfiles hora a hora en W (diagnóstico) |
| `switch.carga_valle_control` | Encendido: manda. Apagado: simula |
| `switch.carga_valle_sol_termina` | Encendido: la carga de corrección carga desde la red solo lo justo para que el sol la termine de llenar, si puede, y si hoy y mañana son Valle entero y el sol de mañana la llena, hoy no carga. Apagado: la llena la red |
| `number.carga_valle_margen_prevision` | Cuánto se le quita a la previsión solar (15 %) |
| `number.carga_valle_prudencia` | Desviaciones típicas que se suman al consumo medio (1) |
| `sensor.carga_valle_soc_estimado` | SOC real estimado: el del BMS menos la deriva. En los atributos, el del BMS, la deriva, si es medida o por días (`origen_deriva`) y el margen |
| `sensor.carga_valle_margen_soc` | ± del SOC estimado |
| `sensor.carga_valle_ultima_carga_completa` | Cuándo se llenó la batería por última vez |
| `sensor.carga_valle_dias_sin_carga_completa` | Días desde entonces |
| `binary_sensor.carga_valle_carga_correccion` | La carga en marcha es de corrección: la automatización de la casa no debe cortarla por SOC, sino al llenarse |
| `binary_sensor.carga_valle_carga_sin_arrancar` | La carga desde la red está encendida en Valle y la batería no carga |
| `number.carga_valle_dias_correccion` | Días sin llenarse a partir de los que hay carga de corrección (3) |
| `number.carga_valle_deriva_soc` | Puntos que el SOC del BMS se desvía cada día sin llenarse (2,5). Con SOC propio, solo se usa mientras ese sensor no dé dato |

## Qué necesita

Obligatorio:

- El **SOC de la batería**, su **capacidad útil** (kWh) y la **potencia
  máxima** que se puede importar de la red (kW). De noche, lo que gasta la
  casa le quita potencia a la carga.
- El **consumo de la casa**: un sensor de potencia (W o kW) con
  `state_class: measurement`, para que el recorder guarde sus estadísticas
  horarias.
- Un sensor binario (o `input_boolean`) que diga si **hoy es día con
  periodos** (`on`) o de Valle entero (`off`).
- La previsión de [Solcast](https://github.com/BJReplay/ha-solcast-solar)
  «Pronóstico hoy» (atributo `detailedHourly` o `detailedForecast`).
- El **ayudante del objetivo** de la carga (`input_number` o `number`, en %)
  y el **interruptor** que la pone en marcha (`input_boolean` o `switch`).
  Lo que haya detrás tiene que cargar hasta ese objetivo y parar.

Opcional:

- El mismo sensor de día con periodos, **para mañana**. Sin él, sale del
  calendario de la tarifa: fines de semana y festivos nacionales de fecha
  fija.
- Solcast «Pronóstico mañana»: justo después de medianoche, el de hoy aún
  puede traer el día anterior.
- El **SOC mínimo de cada tramo** del inversor en un día con periodos (a las
  00, 08, 10, 14, 18 y 22 h) y el de los días de Valle entero. Sin ellos, se
  supone que en Valle la batería no descarga y en el resto baja hasta el
  20 %.
- Los **precios** en €/kWh de Valle, Llano y Punta (por ejemplo, ayudantes
  `input_number`) y, si se quiere, el de los excedentes (sin él, 0). Sin
  ellos, o si alguno no está disponible, cubre solo la Punta.
- Un **SOC propio**, más de fiar que el del BMS (por ejemplo, una cuenta de Ah
  hecha en Home Assistant). La deriva se mide contra él en vez de suponerla por
  días, y corregir a mano el SOC del BMS no descuadra la cuenta.
- El **voltaje de la celda más alta** del BMS y el de batería llena (3,44 V
  por defecto). Sin él no se estima la deriva ni hay cargas de corrección.
- La **corriente de la batería** (positiva cargando, o marcar que es
  negativa), la corriente mínima (3 A) y la espera (5 min): sin ella no se
  comprueba que la carga arranque.
- A quién **avisar** (una entidad notify, por ejemplo de Telegram) y qué
  entidades copiar en el aviso. Siempre deja además una notificación en Home
  Assistant.
- Un **interruptor que puede apagar la carga** por su cuenta: si está
  encendido cuando toca cargar, el motivo lo dice.
- El **estado del inversor** (en un Deye con Sunsynk, «Overall state»): si
  está en `standby` (o `fault`) no carga desde la red, y el aviso y el motivo
  lo dicen.

Con cargas de corrección, la automatización que corta la carga tiene que
mirar `binary_sensor.carga_valle_carga_correccion`: mientras esté encendido,
no cortar por SOC y sí al llegar la celda más alta al voltaje de lleno.

La batería se modela con rendimientos típicos de un inversor híbrido a
partir de su capacidad: 98 % cargando con sol, 90 % desde la red, 94 %
descargando y 50 W de consumo propio con la batería parada.

Las horas de los periodos son las de la 2.0TD en la península y Baleares:
Valle de 0 a 8, Punta de 10 a 14 y de 18 a 22, y Llano el resto. Los
precios pueden cambiar; los horarios, no sin tocar el código.

## Instalación

Marketplace (antes HACS) → ⋮ → Repositorios personalizados → esta URL, categoría
Integración.
Instalar, reiniciar Home Assistant y añadir «Carga Valle» en Ajustes →
Dispositivos y servicios.

El porqué de cada decisión está en [docs/DECISIONES.md](docs/DECISIONES.md).
