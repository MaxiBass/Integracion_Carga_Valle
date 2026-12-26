# Decisiones de diseño

Sin datos de la casa del autor: este repositorio es público.

## 1. Para qué

Asegurar la **Punta** en los días en que el sol no va a bastar, sin tener que
acordarse de activar a mano la carga desde la red. **No busca ahorrar
mucho**: pasar energía de Valle por la batería tiene un rendimiento en torno
al 80–85 %, y frente al Llano casi no queda margen. Frente a la Punta sí. Por
eso el objetivo es la Punta; el Llano se cubre con el sol que sobre.

Cargar de más también cuesta: si luego hace sol, ese sol se exporta en vez de
guardarse. Con el objetivo «solo Punta» se carga pocas noches.

Qué periodos se cubren lo deciden los precios de la tarifa, si se le dan
(§3, «Qué periodos cubrir»): con los habituales de la 2.0TD sale solo la
Punta, y si cambian (otra comercializadora, un Valle muy barato, una tarifa
casi plana) se ajusta sin tocar nada más.

## 2. Cuándo decide

- En la madrugada de los días con tarifa por periodos, al empezar el Valle
  (a las 00:05), con la previsión solar de ese momento. Se empieza pronto
  porque la potencia para cargar es poca: la importación máxima menos lo
  que gasta la casa de noche.
- Durante la madrugada la cuenta se rehace cada minuto con el SOC real, y la
  carga acaba cuando llega a la consigna (§3). Para empezar a cargar tienen
  que faltar más de 1 punto: una carga acabada no se repite porque la
  batería pierda un poco parada.
- Si el día es Valle entero no hace nada: la carga del siguiente día con
  periodos se decide esa madrugada, con el sol del día anterior ya en la
  batería.
- De día enseña lo que hará esa noche: simula lo que queda del día para
  saber con qué SOC se llegará a medianoche y planea la madrugada con la
  previsión de mañana.

**Día de tarifa no es día laborable.** En la 2.0TD son Valle entero los
sábados, los domingos, el 6 de enero y los festivos nacionales de fecha fija
que no se pueden sustituir: 1 de enero, 1 de mayo, 15 de agosto, 12 de
octubre, 1 de noviembre y 6, 8 y 25 de diciembre. Los autonómicos, los
locales y los de fecha variable (Viernes Santo) son días con periodos. Por
eso la integración no usa el calendario laboral: recibe un sensor binario
que dice si hoy es día con periodos. Para mañana, otro igual o, si no se
indica, la lista de arriba.

## 3. Qué calcula

Simula el día hora a hora, desde ahora hasta medianoche:

- el sol previsto por horas (Solcast), menos un margen (15 % por defecto,
  como en Termo Solar: la previsión se pasa más veces de las que se queda
  corta, sobre todo los días malos);
- el consumo previsto por horas (§4);
- el sol que sobra carga la batería; lo que falta sale de ella hasta el SOC
  mínimo del tramo del inversor y el resto, de la red;
- parada, la batería pierde un poco cada hora (el consumo propio del
  inversor).

**SOC necesario:** el más bajo a las 08:00 con el que la simulación no
importa en los periodos que se cubren (la Punta; abajo, cuándo también el
Llano). Una importación de hasta 0,05 kWh se da por nula: no se
carga por migajas. Nunca pasa del máximo del ayudante del objetivo.

Desde la v0.4.0, si ni con el 100 % se evita del todo, no se pide más carga por
cada 0,05 kWh que rebaje: se elige el SOC que menos cuesta, sumando lo que se
importa en los periodos que se cubren, el sol que se exportaría por no caber y
un poco por cada punto cargado (`ESFUERZO`: cada kWh cargado de más tiene que
evitar al menos 0,1). Antes, dos escalones de 0,047 kWh (el consumo propio del
inversor) bastaban para pedir 10 o 20 puntos más, a veces por haber **más** sol,
y el estado iba y venía entre «cargará» y «no hará falta». Con cuatro semanas de
datos reales, la misma Punta y el mismo gasto; repitiéndolas hasta siete con la
deriva, tres cargas de corrección menos.

**Consigna:** el SOC necesario más lo que la batería perderá parada (o
ganará con el sol de primera hora) desde ahora hasta las 08:00. Es lo que se
escribe en el ayudante, porque lo que para la carga lo compara con el SOC
del momento.

Calcula también cuánto cabe cargar esa noche (la potencia que deja libre la
casa, hora a hora, hasta las 08:00) y lo dice si no alcanza, y cuánto se
importaría en Punta y en Llano con y sin carga. Lo que cabe de noche se mira con
el consumo medio, sin la prudencia (desde la v0.4.0): con ella decía «solo cabe
hasta el 30 %» noches en las que cabía mucho más, y descartaba que el sol
terminara la carga de corrección.

**Qué periodos cubrir.** Con los precios (€/kWh de Valle, Llano, Punta y
excedentes, de cuatro entidades opcionales) se mira, para el Llano y para
la Punta, si compensa cargar para no importar en ellos:

- lo que **se gana** el día que la carga hace falta, por cada kWh que llega
  a la casa: el precio del periodo menos lo que cuesta ese kWh traído del
  Valle por la batería (el Valle más las pérdidas de cargar y descargar);
- lo que **se pierde** el día que la carga sobra: la red se pagó y el sol
  que habría ocupado su sitio en la batería se exporta, al precio de los
  excedentes (si el inversor no exporta y lo recorta, poner 0).

Se cubre el periodo si lo primero supera a lo segundo: como si fuera igual
de probable que la carga haga falta que que sobre (de cuánto se carga ya se
encarga la prudencia, §4). Si no compensa en ninguno, no carga y lo dice.
Sin precios, o si alguna de sus entidades no está disponible, solo la Punta,
como antes de tenerlos.

Con los rendimientos típicos (un kWh de Valle llega a la casa costando un
18 % más) y precios de ejemplo de Valle 0,09, Llano 0,12, Punta 0,21 y
excedentes 0,04 €/kWh: en Punta se ganan 0,104 €/kWh y en Llano 0,014, y
cargar de más pierde 0,063. Se cubre solo la Punta. Con un Valle a 0,05, el
Llano también compensa; con todo al mismo precio, nada.

Los horarios de los periodos no salen de los precios: son los de la 2.0TD
(§8).

**La batería** se mueve con tres equivalencias entre kWh y puntos de SOC,
distintas por las pérdidas: el sol que sube un punto, la red que sube un
punto y lo que recibe la casa por cada punto que baja. A ellas se suma lo
que pierde parada. Salen de la capacidad útil con rendimientos típicos: 98 %
cargando con sol, 90 % desde la red, 94 % descargando y 50 W de consumo
propio. En la casa del autor quedan muy cerca de las medidas, así que no se
piden en el alta.

## 4. Consumo previsto

Se usa el **consumo total** de la casa, aprendido hora a hora (§6), con un
perfil para los días con periodos y otro para los de Valle entero.

El borrador proponía restar las cargas que solo funcionan con excedente
(termo, depuradora, bomba de calor). Probado con datos reales salía peor:
cargaba de menos, porque algunas de esas cargas también se llevan energía de
la batería (el termo, cuando calienta con lo que haya). Con el total, los
días de sol se prevé de más, pero esos días la batería ya llega sin cargar.

**Prudencia.** La previsión de cada hora es la media más *prudencia*
desviaciones típicas (1 por defecto). Las dos se llevan con media móvil de
peso 0,2:

    d = consumo − media
    media ← media + 0,2·d
    varianza ← 0,8·(varianza + 0,2·d²)

El consumo de una casa varía mucho de un día a otro y, al llegar el frío,
sube semana a semana: la media móvil va por detrás y se queda corta la mayoría de
los días. El día que se queda muy corta es justo el que acaba importando en
Punta.

En las pruebas con seis semanas de datos reales, la Punta que se escapaba
con la media sola era la de un único día, en el que la casa gastó más del
doble de lo previsto. Con la media más una desviación, la previsión queda
por encima de lo real casi todos los días y esa Punta desaparece. A cambio
se carga más noches, y algún día de sol que sigue a uno malo se exporta algo
más. Aun así, en esas semanas el ahorro total salió mayor.

Probado y descartado con los mismos datos:

- una reserva fija de puntos de SOC sobre el objetivo, que era lo que
  proponía el borrador;
- rebajar más la previsión solar;
- subir el consumo un porcentaje fijo.

Ninguno cubría ese día. Lo que lo cubre es prever por encima de la media en
proporción a lo que varía cada hora, y eso es la desviación.

Con prudencia 0 se usa la media; el ajuste llega hasta 3. Mientras no hay
nada aprendido, se suponen 400 W en cada hora.

## 5. Cómo actúa

Con «Control» apagado (por defecto) solo calcula y explica. Aprende y guarda
igual.

Con «Control» encendido, cuando la decisión es cargar:

1. Escribe la consigna en el ayudante del objetivo, dentro de su `min` y su
   `max`.
2. Después enciende el interruptor de la carga. En ese orden porque lo que
   hay detrás suele mirar el objetivo al encenderse, y rechazar la carga si
   el SOC ya llega.

Y nada más:

- **Nunca apaga nada.** Parar la carga al llegar, con sol o al acabar el
  Valle es cosa de lo que haya detrás del interruptor. La integración no
  escribe en el inversor. Así, si la integración falla a media noche, la carga
  se para igual. Si lo que hay detrás es una automatización de Home Assistant
  (como en la casa del autor) y cae **Home Assistant entero**, nadie la para: el
  inversor sigue cargando, también en Llano y Punta, hasta que vuelva o se llene
  la batería.
- Si el interruptor se apaga antes de llegar (alguien lo para, o lo de
  detrás rechaza la carga), lo vuelve a intentar pasados 5 minutos. Como
  mucho tres veces por noche; a la tercera lo deja y avisa en el registro.
- Con la carga en marcha, solo sube el objetivo si se queda corto, por
  ejemplo si a media noche aprende el día anterior. Nunca lo baja.
- Apagar «Control» no para una carga en marcha: la para lo de siempre.
- El objetivo se queda en el ayudante como lo dejó; no se restaura.
- Tras una orden espera 30 s a que cambien las entidades antes de mandar
  otra.

## 6. Lo que aprende y dónde lo guarda

El consumo se aprende de las **estadísticas horarias del recorder**: la
potencia media de una hora, en kW, es su energía en kWh. Así no hace falta
medir nada mientras tanto, se aprende igual en simulación y, recién
instalada, ya parte de un mes de historia.

- Al darse de alta lee las cuatro últimas semanas en una sola consulta.
- Después, cada madrugada a partir de las 00:01, el día anterior. Si aún
  falta su última hora, lo reintenta cada 2 minutos hasta la 01:00 y luego
  lo aprende con lo que haya. Si Home Assistant estuvo parado unos días,
  aprende los que faltan.
- Un día cuenta si tiene al menos 20 horas con dato. Va al perfil que dijo
  el sensor de tarifa ese día; los que no vio (antes del alta, o con Home
  Assistant parado) van por el calendario de la tarifa.
- Si el recorder no tiene estadísticas del sensor, avisa una vez en el
  registro.

En `.storage/carga_valle` guarda:

- los dos perfiles y hasta qué día ha aprendido;
- lo que dijo el sensor de tarifa los últimos 40 días;
- la última deriva medida (§9), solo si cambia 1 punto o pasa una hora;
- los últimos SOC mínimos conocidos, para seguir con ellos si sus entidades
  dejan de estar disponibles;
- la memoria de la noche: la consigna, si estaba cargando y a qué hora
  llegó.

Se escribe al minuto de cambiar algo, no en cada vuelta. El almacén de Home
Assistant aplaza la escritura mientras le sigan llegando peticiones: pidiendo
guardar cada minuto con un minuto de retraso, no escribiría hasta parar.

Los encendidos de cada noche no se guardan. Tras un reinicio, la cuenta de
tres vuelve a empezar.

## 7. Entidades

`entity_id` fijos, como en Termo Solar, para que paneles e historial no
dependan de cómo se llame el dispositivo. No cambiarlos.

| Entidad | Qué es |
|---|---|
| `sensor.carga_valle_estado` | esperando / cargará / cargando / cargada / no hace falta / día de Valle / sin datos |
| `sensor.carga_valle_motivo` | la explicación, en una frase |
| `binary_sensor.carga_valle_orden` | lo que manda (o mandaría) |
| `sensor.carga_valle_objetivo` | SOC necesario a las 08:00; consigna y demás, en atributos |
| `sensor.carga_valle_energia` | kWh de red que pide la carga |
| `sensor.carga_valle_importacion_prevista` | Punta sin cargar; con carga y Llano, en atributos |
| `sensor.carga_valle_consumo_casa` | consumo previsto de 08 a 24 h; los perfiles, en atributos |
| `switch.carga_valle_control` | encendido: manda; apagado: simula |
| `switch.carga_valle_sol_termina` | encendido: la carga de corrección deja que el sol la termine si puede (§9) |
| `number.carga_valle_margen_prevision` | % que se le quita a la previsión solar |
| `number.carga_valle_prudencia` | desviaciones que se suman al consumo medio |
| `sensor.carga_valle_soc_estimado` | SOC real estimado (§9); SOC del BMS, deriva y margen, en atributos |
| `sensor.carga_valle_margen_soc` | ± del SOC estimado |
| `sensor.carga_valle_ultima_carga_completa` | cuándo se llenó la batería por última vez |
| `sensor.carga_valle_dias_sin_carga_completa` | días desde entonces |
| `binary_sensor.carga_valle_carga_correccion` | la carga en marcha es para llenarla: no cortarla por SOC |
| `binary_sensor.carga_valle_carga_sin_arrancar` | la carga está encendida en Valle y la batería no carga |
| `number.carga_valle_dias_correccion` | días sin llenarse a partir de los que hay carga de corrección |
| `number.carga_valle_deriva_soc` | puntos que el SOC del BMS se desvía cada día sin llenarse |

Los ajustes del día a día («Control», margen, prudencia, días entre cargas
completas y deriva) son entidades y se
guardan en las opciones de la entrada sin recargar. Las entidades de origen,
la capacidad de la batería y la potencia de la red se cambian en
Configurar; eso recarga la entrada sin perder lo aprendido.

## 8. Pendiente

- Avisar con una notificación, no solo en el registro, cuando el
  interruptor se apaga tres veces antes de llegar. (Que la batería no cargue
  con el interruptor encendido ya avisa: §9.)
- La deriva crece también durante el día; se simula con la de la hora de
  decidir.
- Algunos atributos (SOC previstos, importaciones) cambian casi cada minuto
  y el recorder guarda cada cambio. Si pesa, sacarlos del recorder o
  redondearlos más.
- Solo la 2.0TD con el horario de la península y Baleares.

## 9. El SOC del BMS se desvía: cargas de corrección y vigilancia

**El problema.** Un BMS que cuenta amperios (un JK-BMS, por ejemplo) puede
contar de más siempre en el mismo sentido: su SOC se va desviando hacia arriba
unos puntos cada día y solo se corrige al llenarse la batería (la celda más
alta llega a su voltaje de lleno y el BMS pone el 100 %). Con varios días sin
llenarse puede marcar un 10–15 % de más, y la batería se vacía de verdad
mientras el BMS aún marca un 20 o un 30 %. No sirve calibrarlo contra la
corriente del inversor (tampoco es fiable) ni corregir el SOC con un factor
fijo.

**La deriva.** Se apunta cuándo se llenó por última vez: la celda más alta
(`celda_maxima`) un minuto en su umbral (`tension_llena`, 3,44 V por
defecto). Al darse de alta, o si no hay ninguna apuntada, se busca la última
en las estadísticas del recorder (30 días). La deriva es días desde entonces
× `deriva_soc` (2,5 puntos por día por defecto) y el SOC estimado, el del BMS
menos la deriva, con un margen de ± la mitad de la deriva (sale de pocos días
de datos). No se usa el voltaje en reposo: en LFP la curva es plana entre el
20 y el 90 %.

El BMS también corrige su SOC al vaciarse: con la celda más baja en su
voltaje de vacía se pone a 0 %, y ahí el 0 % es de verdad (pasó el 17-dic).
Desde la v0.3.5, el SOC del BMS un minuto en 0 % se apunta como vaciado
(`ultima_vacia`; al arrancar, si no hay ninguno, el último del historial: el
final de la hora en que el mínimo fue 0) y la deriva cuenta desde lo último,
lleno o vacío. Los días sin llenarse siguen contando desde la última carga
completa: el BMS solo se corrige en el 0 %, y la carga de corrección sigue
haciendo falta.

**La deriva, medida** (desde la v0.5.0; `soc_propio`, opcional). Contar por días
falla de dos maneras: la deriva de verdad depende de la energía que entra y sale,
no de los días; y si alguien corrige el SOC del BMS (a mano o con una
automatización), se seguía restando un desvío que ya no existía. Con otro SOC más
de fiar, la deriva es lo que el BMS marca por encima de él en ese momento.

- No se sustituye el SOC del BMS por el propio: el inversor para de descargar, y
  la casa corta la carga, con el del BMS. Hacen falta los dos: el propio dice
  cuánta batería hay y la diferencia pasa la consigna y los mínimos de una escala
  a la otra.
- Si el SOC propio marca más que el BMS, la deriva es 0 (se cree al más bajo). Si
  marca 5 puntos más o peor (`DESVIO_IMPOSIBLE`), esa medida no se usa: el BMS se
  desvía hacia arriba, así que uno de los dos está mal.
- Si el SOC propio falta, se sigue por días, con `deriva_soc`, desde la última
  medida (`medida`, en disco) o desde la última vez que el BMS se corrigió solo, lo
  más reciente. Una corrección hecha mientras falta no se ve hasta que vuelve.
- Si el sensor propio se crea de nuevo y arranca copiando el SOC del BMS, la deriva
  sale 0 hasta la primera carga completa. No se puede distinguir de una corrección.
- Las cargas de corrección siguen igual, por días: el SOC propio también necesita
  una carga completa de vez en cuando para recolocarse.
- El margen es de 2 puntos (`MARGEN_MEDIDA`), más lo de por días si falta.

**Llena en flotación** (desde la v0.4.0). Después de llenarse, el BMS puede
pedir menos voltaje hasta que el SOC baja bastante. Una carga «hasta llenarla»
que empiece entonces no llega nunca al umbral de la celda, y la carga completa no
se apuntaba. También se da por llena si, con la carga desde la red encendida,
durante 30 minutos seguidos el BMS marca 98 % o más, entra menos corriente que
`corriente_minima` y la celda más alta está a menos de 0,08 V de su umbral (si no
entrara corriente porque el inversor no la da, la celda estaría más baja).

**Qué cambia en la decisión.** Se simula en la escala real: el SOC estimado y
los mínimos del inversor menos la deriva, porque el inversor para de
descargar cuando el **BMS** marca el mínimo. La consigna se escribe en la
escala del BMS (lo real más la deriva), que es con la que la casa corta la
carga. Ojo: una deriva pareja, sola, no cambia la consigna en la escala del
BMS, porque los mínimos también van en ella. Cambia en los dos extremos:

- **Abajo**: si el 0 % real llega antes de que el BMS marque el mínimo del
  tramo, ese tramo da menos energía de la que parece, y se carga más.
- **Arriba**: si lo necesario más la deriva no cabe en el 100 % del BMS, hay
  que llenarla, y la casa no debe cortar por SOC: el BMS llega al 100 % antes
  de que esté llena. «Carga de corrección» se enciende, pero desde la v0.4.0 no
  queda apuntada: se vuelve a decidir cada minuto y, si la previsión mejora,
  deja de hacer falta. Lo de abajo («una vez empezada sigue hasta que se llene»)
  queda para las que tocan por días.

**Carga de corrección.** Si al acabar el día habrán pasado `dias_correccion`
días o más (3 por defecto) sin llenarse y la simulación con el sol de ese día
(con el margen) no llega al 99 %, a las 00:05 se carga desde la red con la
consigna al 100 % y `binary_sensor.carga_valle_carga_correccion` encendido
(solo con «Control»). Sin mirar precios: es el coste de que el SOC sea de
fiar. También los días de Valle entero. Una vez empezada,
sigue hasta que se llene, aunque al subir el SOC la simulación
ya diga que el sol bastaría: se decide cada minuto con el SOC de ese momento
y, si no, a mitad de carga dejaría de ser de corrección y la casa podría
cortarla por SOC con el BMS marcando de más (pasó la primera noche, v0.3.0).
La hora de inicio se guarda en la memoria (`correccion`). Si se llena (se
detecta la carga completa), la deriva vuelve a 0 y se da por hecha: «Cargada»
y esa noche ya no se vuelve a cargar. De día, el estado avisa si esa noche
tocará.

**Carga de corrección con el sol** (desde la v0.3.2; `sol_termina`, encendido
por defecto). Llenarla entera desde la red es caro si el sol del día podría
terminarla. Cuando toca, se busca el SOC más bajo con el que, cargando en el
Valle, la simulación con el sol del día (con su margen) llega al 99 %, y se
carga hasta ahí más `MARGEN_SOL` (5 puntos), en la escala del BMS y sin bajar
de lo que pediría una noche normal. Es una carga normal: la casa la corta por
SOC y «Carga de corrección» no se enciende. Una vez empezada sigue hasta su
consigna, y esa noche no se vuelve a cargar. Se llena desde la red, como
antes, si:

- el sol del día no la termina ni cargando hasta el 94 %, o haría falta
  tanto como llenarla;
- el último intento con el sol no la llenó (la hora del intento se guarda en
  la memoria, `intento_sol`, y se olvida en cuanto se llena);
- al acabar el día habrán pasado `dias_correccion` + `DIAS_TOPE_SOL` (2) días
  sin llenarse, por si se pierde la memoria o Solcast falla dos veces.

Así, con un pronóstico malo, la batería pasa como mucho un día más sin
llenarse. Si no se sabe cuándo se llenó por última vez, no hay
cargas de corrección.

**Cuando la casa se come lo que se puede importar** (desde la v0.3.3). De
noche la batería solo carga con lo que la casa deja libre de `potencia_red`:
con calefacción eléctrica encendida (por ejemplo, 3,6 kW de 4 posibles) a la
batería le quedan unos cientos de vatios y una carga de corrección no llega a
llenarla en toda la noche. La integración no puede
apagar nada (§5), así que no cambia la decisión (la energía de Valle que entra
sirve igual) y lo explica:

- con la carga en marcha, con la media del consumo de los últimos 15 minutos
  (`consumo_ahora`; las estufas van y vienen), calcula hasta dónde llegará a
  este paso al acabar el Valle (atributos `libre_kw` y `al_paso`) y, si no
  llega a la consigna (o, en la de corrección, a llenarse), lo dice en el
  motivo. Si no se llena, la noche siguiente vuelve a tocar;
- de día, si con el consumo previsto no cabe llenarla esta noche, el motivo
  de «cargara» lo avisa;
- la vigilancia no da la carga por «sin arrancar» mientras lo libre sea menos
  de 0,5 kW (`limitada_por_casa` en «Carga sin arrancar»), y el aviso incluye
  el consumo de la casa y lo que se puede importar.

**En un día de Valle entero** (desde la v0.3.5) la carga de corrección no
acaba a las 08:00: sigue de día hasta llenarla, al mismo precio. Si no empezó
de noche (el inversor parado, HA caído…), empieza de día en cuanto toque y el
sol que queda no la vaya a llenar. Entre semana, de noche, las estufas pueden
dejarle muy poco sitio (17-dic); un sábado o un domingo, con el sol y la red
durante el día, sí se llena. Ese día, una vez llena, ya no vuelve a empezar.
De día no se calcula hasta dónde llegará con lo que gasta la casa (el sol
también carga).

**Si mañana también es Valle entero** (desde la v0.3.6, un sábado o un
puente), antes de empezar la carga de corrección se simula el resto de hoy
sin cargar y después mañana con su previsión (con el margen). Si el sol de
mañana la llena, hoy no se carga desde la red: se la deja al sol y no se
gasta nada. Solo se mira mañana (Solcast da más días, pero sin detalle por
horas fiable). No se espera:
- si mañana tiene periodos: esa noche ya carga lo que haga falta, y el sol del
  día con periodos termina la corrección (`con_sol`);
- con «Que el sol termine la carga de corrección» apagado;
- si al acabar mañana se pasaría del tope (días entre cargas completas + 2);
- si el último intento con el sol, de otro día, no la llenó;
- si la corrección ya empezó: sigue hasta llenarse.
La espera queda apuntada como un intento con el sol (`intento_sol`): si
mañana no se llena, la siguiente corrección la hace la red.

**Cómo encaja con la casa.** La integración sigue sin apagar nada (§5). La
automatización que corta la carga, mientras «Carga de corrección» esté
encendido, no debe cortar por SOC ni por sol (ni rechazar la carga porque el
SOC ya llega o porque hay sol: en un día de Valle entero puede empezar de
día) y sí cortarla cuando la celda más alta llegue al voltaje de lleno
durante 1 minuto, lo mismo que pide la integración para darla por llena (la
carga entra a pulsos y la celda no aguanta mucho seguido por encima).
Si hay un interruptor que puede apagar la carga por su cuenta (p. ej. según
la previsión solar), `anula_carga` hace que el motivo lo diga.

**Vigilancia de la carga.** Que el interruptor diga «encendido» no prueba que
la batería cargue. Con la carga desde la red encendida, en Valle, con el SOC
del BMS más de 3 puntos por debajo del objetivo y la batería sin llenar, si
en `espera_arranque` minutos (5) la corriente (`corriente_bateria`, positiva
cargando o con `carga_negativa`) no pasa de `corriente_minima` (3 A), se
enciende `binary_sensor.carga_valle_carga_sin_arrancar` y se avisa: una
notificación en Home Assistant y, si está configurado, la entidad notify de
`aviso`, con la corriente, el SOC, el objetivo y el estado de las entidades
de `aviso_entidades` (para saber después por qué). Lo mismo si deja de cargar
a medias. Un aviso cada 12 horas como mucho. No reintenta: apagar y volver a
encender sería apagar algo.

**El inversor en standby** (desde la v0.3.4; `estado_inversor`, opcional). Con
la batería por debajo de su SOC de apagado, un inversor híbrido puede quedarse
en `standby`: la casa va directa de la red y la carga desde la red no arranca
aunque todo esté encendido, y no se arregla volviendo a encenderla (pasó dos
noches). Con el sensor del estado del inversor, si está en `standby` o `fault`
(`ESTADOS_PARADO`, sin distinguir mayúsculas):

- el motivo lo advierte cuando toca o va a tocar cargar, también de día, para
  verlo antes de las 00:05 (y una vez en el registro);
- la vigilancia lo da por «sin arrancar» aunque la casa se coma lo que se
  puede importar (parado no carga de ninguna forma), con la misma espera;
- el aviso dice que el inversor está parado y que hay que sacarlo de ese
  estado. Es otra causa: sale aunque esa noche ya se avisara de que no carga,
  y como mucho uno cada 12 horas. «Carga sin arrancar» lo enseña en
  `inversor_parado`.

La integración no intenta despertarlo: sería escribir en el inversor (§5).
