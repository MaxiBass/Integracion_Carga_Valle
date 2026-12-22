# Integracion_Carga_Valle

Repositorio de la integración custom de Home Assistant «Carga Valle»
(dominio `carga_valle`) de Maxi: decide, en la madrugada de los días con
tarifa por periodos, hasta qué SOC cargar la batería desde la red en Valle
para que ese día no se importe en Punta. Hermana de Termo Solar
(`../Integracion_Termo_Solar`), con la misma forma: decisión pura con
pruebas, simulación primero y un sensor que explica cada decisión.

**22-dic-2026: subida la v0.4.0 (SOC necesario sin saltos, llenar por el plan se revisa
cada minuto, llena en flotación; docs/DECISIONES.md §3 y §9), pendiente de instalar.**
**Estado (19-dic-2026): instalada y en marcha la v0.3.6 (si hoy y mañana son Valle
entero y el sol de mañana la llena, la carga de corrección no carga hoy desde la red).
La v0.3.5: en días de Valle entero la
carga de corrección sigue de día hasta llenarse; la deriva cuenta también desde el
último vaciado del BMS). La v0.3.4 avisa si el inversor está en standby y la v0.3.3
cuando la casa no deja cargar.** Antes:
**(14-dic-2026): instalada en Home Assistant la v0.3.2 (deriva del SOC del
BMS, cargas de corrección y vigilancia de que la carga arranca, docs/DECISIONES.md
§9; «On/Off Carga de Grid» ya no corta por SOC en una carga de corrección y corta
al llegar la celda más alta un minuto al voltaje de lleno; desde la v0.3.1 la carga
de corrección empezada sigue hasta llenarse; desde la v0.3.2, si el sol puede, solo
carga lo justo para que el sol la termine), con los precios configurados y
«Control» encendido desde el 9-dic.** El análisis con datos reales y
lo que queda por hacer, en `privado/TRASPASO.md`.

Es **público**, porque el Marketplace (antes HACS) no lee repos privados. Por eso:

- **Nunca** subir datos reales de casa (consumos, horarios, precios). Las
  pruebas y la documentación usan valores inventados.
- `privado/` está en `.gitignore`: ahí van el traspaso, los datos reales y
  las comprobaciones con ellos. Antes de cada push, revisar que no se cuela.

## Entorno

- Repo local: `~/Downloads/GitHub/Integracion_Carga_Valle`; en GitHub,
  `MaxiBass/Integracion_Carga_Valle` (público, rama `main`).
- HA real por Samba: `/Volumes/config` (cómo montarlo, en la skill
  `home-assistant-casa`).
- Flujo de `git push` y reglas: `~/.claude/CLAUDE.md`.
- El Marketplace sigue commits, no versiones: para instalar sin la interfaz,
  `update.install` sobre la entidad `update.*` con `version` = hash corto.

## Estructura

```
custom_components/carga_valle/
  plan.py         la decisión (sin Home Assistant): simula_dia, objetivo,
                  planear, decidir, Perfil (el consumo con prudencia),
                  a_cubrir (qué periodos compensa cubrir con los precios) y
                  la deriva del SOC del BMS y las cargas de corrección (§9)
  gestor.py       lee entradas, llama a plan, manda, aprende del recorder,
                  disco; apunta las cargas completas y vigila que la carga
                  arranque (avisa por notify)
  const.py        entidades de origen, ajustes y tiempos
  __init__.py     alta y baja de la entrada
  sensor.py       estado, motivo, objetivo, energía, importación prevista,
                  consumo, SOC estimado y su margen, última carga completa
  binary_sensor.py  «Orden de cargar», «Carga de corrección», «Carga sin arrancar»
  switch.py       «Control» (apagado = simulación) y «Que el sol termine la
                  carga de corrección»
  number.py       margen de la previsión solar, prudencia, días entre cargas
                  completas y deriva diaria del SOC
  entity.py       base de las entidades y dispositivo
  config_flow.py  alta y Configurar (entidades de origen, capacidad y potencia)
  diagnostics.py  diagnóstico descargable
  strings.json, translations/, icons.json
  brand/          icono propio (HA lo lee de aquí al arrancar)
docs/DECISIONES.md  por qué es así; NO va en custom_components
docs/icono/generar.py  dibuja brand/icon.png e icon@2x.png (necesita pillow)
tests/test_carga_valle.py
privado/            NO se sube: traspaso, datos reales, backtest con plan.py
```

## Antes de tocar nada, lee `docs/DECISIONES.md`

- No cambiar los `entity_id` ni los `unique_id` (§7).
- Simulación primero: «Control» apagado por defecto; no toca nada.
- Con «Control» encendido solo escribe en `input_number.cargar_de_grid_soc`
  y enciende `input_boolean.cargar_de_grid`, en ese orden (§5). **Nunca
  apaga nada**: parar la carga es cosa de la automatización de Maxi «On/Off
  Carga de Grid». No escribir directamente en el inversor Deye.
- El día de tarifa sale de `binary_sensor.tarifa_dia_laborable`, no de
  `binary_sensor.dia_laborable` (calendario laboral).
- Lo aprendido vive en `.storage/carga_valle` (§6). Pedir guardar solo
  cuando algo cambie: el almacén de HA aplaza la escritura con cada
  petición.
- Si cambia la decisión (`plan.py`), repetir el backtest de
  `privado/analisis/backtest_plan.py` (necesita un Python con pandas) y
  compararlo con las tablas de `privado/TRASPASO.md`.
- Reiniciar Home Assistant, solo con el «sí» de Maxi.

## Flujo para editar

1. Editar en el repo, dentro de `custom_components/carga_valle/`.
2. Pasar las pruebas (abajo).
3. Commit y push, revisando antes el diff y que no va nada de `privado/`
   (ver `~/.claude/CLAUDE.md`).
4. Subir la `version` de `manifest.json` cuando esté listo para probar.
5. Actualizar desde el Marketplace (o `update.install`) y reiniciar HA (preguntando).

No copiar directamente en `/Volumes/config/custom_components/carga_valle`
sin editar antes en el repo.

## Pruebas

```bash
python3 -m venv /tmp/hav
/tmp/hav/bin/pip install homeassistant==2026.11.0
/tmp/hav/bin/python tests/test_carga_valle.py
```

El venv de `/tmp` lo borra a medias la limpieza de macOS; si `import
homeassistant` falla, recrearlo con `python3 -m venv --clear /tmp/hav`.
