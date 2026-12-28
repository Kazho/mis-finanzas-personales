"""Proyeccion de rentabilidad de cuentas de ahorro segun una tasa anual configurada.

Las cuentas/fintech chilenas (Mach, Tenpo, Mercado Pago, Copec Pay, etc.) acreditan interes
todos los dias sobre el saldo — y ese interes de ayer pasa a formar parte del saldo que genera
el interes de hoy. Osea, la tasa que configuras es una tasa NOMINAL anual capitalizable a
diario: la ganancia real en un año es mayor que "saldo * tasa/100" (interes simple), porque
cada dia compone sobre lo ya ganado. Todas las funciones de este modulo parten de una tasa
diaria (`tasa_anual / 365`) y componen dia a dia para el periodo que corresponda.

Soporta una tasa simple, o una tasa en dos tramos (por ejemplo cuando la
plataforma paga mas sobre cierto monto, o con un plan premium que hay que
pagar mensualmente): el tramo hasta `monto_umbral` gana `tasa_base`, y lo que
excede ese monto gana `tasa_premium`. Si el tramo tiene un `costo_mensual`
asociado (por ejemplo, la suscripcion a un plan premium), la ganancia se
calcula comparando "activar el tramo pagando el costo" contra "no activarlo y
ganar la tasa_premium (la tasa normal, sin costo) sobre todo el saldo", y se
usa la que convenga mas segun el saldo actual. Asi, con saldos chicos donde el
costo no se justifica, la proyeccion automaticamente recomienda no pagar el plan.
"""
import datetime

from src.db import get_conn

DIAS_ANIO = 365


def obtener_config(cuenta: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM ahorros_config WHERE cuenta = ?", (cuenta,)).fetchone()
    return dict(row) if row else None


def listar_config() -> dict[str, dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM ahorros_config").fetchall()
    return {r["cuenta"]: dict(r) for r in rows}


def guardar_config(
    cuenta: str,
    tasa_base: float,
    monto_umbral: float | None,
    tasa_premium: float | None,
    costo_mensual: float | None = None,
    abono_mensual: bool = False,
):
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO ahorros_config (cuenta, tasa_base, monto_umbral, tasa_premium, costo_mensual, abono_mensual)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(cuenta) DO UPDATE SET
                tasa_base = excluded.tasa_base,
                monto_umbral = excluded.monto_umbral,
                tasa_premium = excluded.tasa_premium,
                costo_mensual = excluded.costo_mensual,
                abono_mensual = excluded.abono_mensual
            """,
            (cuenta, tasa_base, monto_umbral, tasa_premium, costo_mensual, int(abono_mensual)),
        )


def _tasa_efectiva_periodo(tasa_anual_pct: float, dias: float, mensual: bool = False) -> float:
    """Convierte una tasa nominal anual (%) en la ganancia efectiva (fraccion, no %) para un
    periodo de `dias` dias.

    Por defecto compone dia a dia: (1 + tasa_anual/365)^dias - 1, que es como funcionan la
    mayoria de las cuentas fintech (el interes de ayer pasa a generar interes hoy).

    Con `mensual=True` (para cuentas como Mach, que calculan el interes a diario pero recien
    lo ABONAN al saldo los primeros dias del mes siguiente) se compone una vez por mes en vez
    de dia a dia, porque el interes de este mes todavia no esta en el saldo y no genera
    interes-sobre-interes hasta que se acredite."""
    if mensual:
        tasa_mensual = (tasa_anual_pct / 100) / 12
        periodos = dias / (DIAS_ANIO / 12)
        return (1 + tasa_mensual) ** periodos - 1
    tasa_diaria = (tasa_anual_pct / 100) / DIAS_ANIO
    return (1 + tasa_diaria) ** dias - 1


def _ganancia_con_tramo_periodo(saldo: float, config: dict, dias: float) -> float:
    mensual = bool(config.get("abono_mensual"))
    tramo_base = min(saldo, config["monto_umbral"])
    tramo_extra = max(0.0, saldo - config["monto_umbral"])
    costo_periodo = (config.get("costo_mensual") or 0) * 12 * (dias / DIAS_ANIO)
    return (
        tramo_base * _tasa_efectiva_periodo(config["tasa_base"], dias, mensual)
        + tramo_extra * _tasa_efectiva_periodo(config["tasa_premium"], dias, mensual)
        - costo_periodo
    )


def _ganancia_periodo(saldo: float, config: dict | None, dias: float) -> float:
    """Ganancia estimada para un periodo de `dias` dias, componiendo dia a dia o mensualmente
    segun la configuracion de la cuenta (ver `_tasa_efectiva_periodo`)."""
    if not config or not config.get("tasa_base"):
        return 0.0

    umbral = config.get("monto_umbral")
    tasa_premium = config.get("tasa_premium")
    mensual = bool(config.get("abono_mensual"))

    if umbral is not None and tasa_premium is not None:
        ganancia_sin_tramo = saldo * _tasa_efectiva_periodo(tasa_premium, dias, mensual)
        ganancia_con_tramo = _ganancia_con_tramo_periodo(saldo, config, dias)
        return max(ganancia_con_tramo, ganancia_sin_tramo)

    return saldo * _tasa_efectiva_periodo(config["tasa_base"], dias, mensual)


def ganancia_periodo(saldo: float, config: dict | None, dias: float) -> float:
    """Ganancia estimada si el saldo se mantiene constante durante `dias` dias, componiendo
    el interes dia a dia (no es una simple regla de tres sobre la ganancia anual)."""
    return _ganancia_periodo(saldo, config, dias)


def calcular_ganancia_anual(saldo: float, config: dict | None) -> float:
    """Ganancia estimada en un año si el saldo se mantiene constante, componiendo el interes
    dia a dia (el interes de cada dia se suma al saldo y genera interes al dia siguiente)."""
    return _ganancia_periodo(saldo, config, DIAS_ANIO)


def tasa_observada_reciente(df_ahorros) -> "pd.DataFrame":
    """Para cada cuenta con al menos 2 snapshots que traigan 'rentabilidad_generada' (el campo
    opcional de 'Registrar Ahorro' donde el usuario copia el rendimiento acumulado que la propia
    fintech le muestra), despeja la tasa anual que ESA cuenta realmente pago en el ultimo periodo
    entre dos snapshots consecutivos.

    Se usa el incremento de 'rentabilidad_generada', no el del saldo, porque el saldo tambien se
    mueve por depositos/retiros que la app no puede distinguir en cuentas sin cartola (Tenpo, Mach,
    etc. no entregan un PDF de movimientos) -- la rentabilidad acumulada que la fintech muestra, en
    cambio, sube solo por interes, asi que su delta aisla exactamente lo que se gano.

    Sirve para avisar cuando la tasa real diverge de la que el usuario configuro en 'Registrar
    Ahorro' (letra chica, cambios de condiciones, topes superados) -- la app solo informa, nunca
    ajusta la tasa configurada por su cuenta."""
    import pandas as pd

    filas = []
    con_rentabilidad = df_ahorros.dropna(subset=["rentabilidad_generada"])
    for cuenta, grupo in con_rentabilidad.groupby("cuenta"):
        g = grupo.sort_values("fecha")
        if len(g) < 2:
            continue
        inicio, fin = g.iloc[-2], g.iloc[-1]
        dias = (fin["fecha"] - inicio["fecha"]).days
        saldo_promedio = (float(fin["saldo"]) + float(inicio["saldo"])) / 2
        if dias <= 0 or saldo_promedio <= 0:
            continue
        rendimiento_periodo = float(fin["rentabilidad_generada"]) - float(inicio["rentabilidad_generada"])
        tasa_pct = ((1 + rendimiento_periodo / saldo_promedio) ** (DIAS_ANIO / dias) - 1) * 100
        filas.append(
            {
                "cuenta": cuenta,
                "desde": inicio["fecha"],
                "hasta": fin["fecha"],
                "dias": dias,
                "rendimiento_periodo": rendimiento_periodo,
                "tasa_observada_%": tasa_pct,
            }
        )
    return pd.DataFrame(filas)


def evaluar_plan_con_costo(saldo: float, config: dict | None) -> dict | None:
    """Para tramos con costo mensual (ej. un plan premium): compara activarlo o no al saldo actual.

    Devuelve None si la cuenta no tiene un tramo con costo configurado.
    """
    if not config or not config.get("tasa_base") or not config.get("costo_mensual"):
        return None
    if config.get("monto_umbral") is None or config.get("tasa_premium") is None:
        return None

    mensual = bool(config.get("abono_mensual"))
    ganancia_con = _ganancia_con_tramo_periodo(saldo, config, DIAS_ANIO)
    tasa_normal_efectiva = _tasa_efectiva_periodo(config["tasa_premium"], DIAS_ANIO, mensual)
    ganancia_sin = saldo * tasa_normal_efectiva
    costo_anual = config["costo_mensual"] * 12
    tasa_base_efectiva = _tasa_efectiva_periodo(config["tasa_base"], DIAS_ANIO, mensual)

    punto_equilibrio = (
        costo_anual / (tasa_base_efectiva - tasa_normal_efectiva) if tasa_base_efectiva > tasa_normal_efectiva else None
    )

    return {
        "conviene_activar": ganancia_con > ganancia_sin,
        "ganancia_activando": ganancia_con,
        "ganancia_sin_activar": ganancia_sin,
        "diferencia": ganancia_con - ganancia_sin,
        "costo_anual": costo_anual,
        "punto_equilibrio": punto_equilibrio,
    }


def tasa_efectiva(saldo: float, config: dict | None) -> float:
    """Tasa anual efectiva (%) resultante de aplicar la ganancia calculada (compuesta dia a
    dia) sobre el saldo — va a ser un poco mas alta que la tasa nominal que configuraste."""
    if not saldo or not config:
        return 0.0
    return calcular_ganancia_anual(saldo, config) / saldo * 100


def meses_entre(desde: datetime.date, hasta: datetime.date) -> int:
    """Meses completos entre dos fechas (redondeando hacia arriba), minimo 0."""
    dias = (hasta - desde).days
    if dias <= 0:
        return 0
    return max(1, round(dias / 30.44))


def proyectar_saldo(saldo_inicial: float, config: dict | None, ritmo_mensual: float | None, meses: int) -> dict:
    """Simula mes a mes el saldo de una cuenta hasta una fecha, sumando aportes estimados
    (segun el ritmo de ahorro reciente) y el interes de cada mes segun la tasa configurada.

    Se hace mes a mes (no con una formula cerrada) porque asi el interes se recalcula sobre el
    saldo que va creciendo con los aportes, y si la cuenta tiene tramos (ej. plan premium con
    tope), el mes en que el saldo cruza el tope tambien queda bien reflejado.
    """
    saldo = saldo_inicial
    total_aportado = 0.0
    total_intereses = 0.0
    aporte = ritmo_mensual or 0.0
    dias_por_mes = DIAS_ANIO / 12

    for _ in range(meses):
        if aporte > 0:
            saldo += aporte
            total_aportado += aporte
        interes_mes = _ganancia_periodo(saldo, config, dias_por_mes)
        saldo += interes_mes
        total_intereses += interes_mes

    return {
        "saldo_proyectado": saldo,
        "total_aportado": total_aportado,
        "total_intereses": total_intereses,
        "meses": meses,
    }


INFLACION_DEFAULT = 3.0  # meta de inflacion del Banco Central, para cuando no hay dato de internet


def tasa_real(tasa_nominal_pct: float, inflacion_pct: float) -> float:
    """Tasa anual real (%): cuanto crece tu poder de compra, no solo tus pesos. Usa la relacion de
    Fisher exacta ((1+n)/(1+i) - 1), no la resta simple n - i, que se desvia con inflacion alta."""
    return ((1 + tasa_nominal_pct / 100) / (1 + inflacion_pct / 100) - 1) * 100


def a_pesos_de_hoy(monto_futuro: float, inflacion_pct: float, meses: float) -> float:
    """Descuenta la inflacion de un monto futuro: cuanto valdria hoy en poder de compra."""
    return monto_futuro / (1 + inflacion_pct / 100) ** (meses / 12)


def uf_futura(uf_hoy: float, inflacion_pct: float, meses: float) -> float:
    """Valor estimado de la UF en `meses`, suponiendo que la inflacion se mantiene (la UF se reajusta
    siguiendo al IPC)."""
    return uf_hoy * (1 + inflacion_pct / 100) ** (meses / 12)


def simular_dap(monto: float, tasa_pct: float, dias: int, tasa_es_anual: bool = False) -> dict:
    """Simula un Deposito a Plazo (DAP).

    La mayoria de los simuladores de bancos chilenos muestran la "tasa del periodo" (la tasa ya
    calculada para el plazo completo, ej. "0,30% a 30 dias" — ahi la ganancia es directa:
    monto * tasa). Si en vez de eso tienes una tasa anual, hay que prorratearla por los dias del
    plazo (`tasa_es_anual=True`). Un DAP no compone dentro del plazo (paga interes simple al
    vencimiento), a diferencia de las cuentas fintech que se calculan con `ganancia_periodo`.
    """
    if tasa_es_anual:
        ganancia = monto * (tasa_pct / 100) * (dias / 365)
    else:
        ganancia = monto * (tasa_pct / 100)
    return {"monto_inicial": monto, "ganancia": ganancia, "monto_final": monto + ganancia, "dias": dias}


def optimizar_asignacion(total: float, config_por_cuenta: dict[str, dict]) -> list[dict]:
    """Reparte `total` entre las cuentas configuradas para maximizar la ganancia anual.

    Cada cuenta aporta uno o dos "tramos" de tasa (base, y premium si tiene tope). Se listan
    todos los tramos de todas las cuentas ordenados de mayor a menor tasa EFECTIVA (compuesta
    dia a dia, no la nominal) y se llenan en ese orden con el dinero disponible. Esto es optimo
    cuando los tramos no tienen costo fijo; si una cuenta tiene un costo mensual asociado (plan
    premium), no se considera aqui — revisa la seccion de "cuanto generaria si dejo la plata
    donde esta" para esos casos.
    """
    segmentos = []
    for cuenta, cfg in config_por_cuenta.items():
        if not cfg or not cfg.get("tasa_base"):
            continue
        umbral = cfg.get("monto_umbral")
        tasa_premium = cfg.get("tasa_premium")
        mensual = bool(cfg.get("abono_mensual"))
        if umbral is not None and tasa_premium is not None:
            segmentos.append(
                {
                    "cuenta": cuenta,
                    "tasa_efectiva": _tasa_efectiva_periodo(cfg["tasa_base"], DIAS_ANIO, mensual),
                    "capacidad": umbral,
                }
            )
            segmentos.append(
                {
                    "cuenta": cuenta,
                    "tasa_efectiva": _tasa_efectiva_periodo(tasa_premium, DIAS_ANIO, mensual),
                    "capacidad": float("inf"),
                }
            )
        else:
            segmentos.append(
                {
                    "cuenta": cuenta,
                    "tasa_efectiva": _tasa_efectiva_periodo(cfg["tasa_base"], DIAS_ANIO, mensual),
                    "capacidad": float("inf"),
                }
            )

    segmentos.sort(key=lambda s: -s["tasa_efectiva"])

    restante = total
    asignacion: dict[str, dict] = {}
    for seg in segmentos:
        if restante <= 0:
            break
        monto = min(seg["capacidad"], restante)
        if monto <= 0:
            continue
        entrada = asignacion.setdefault(seg["cuenta"], {"monto_asignado": 0.0, "ganancia": 0.0})
        entrada["monto_asignado"] += monto
        entrada["ganancia"] += monto * seg["tasa_efectiva"]
        restante -= monto

    resultado = [{"cuenta": c, **v} for c, v in asignacion.items()]
    resultado.sort(key=lambda r: -r["ganancia"])
    return resultado


def evaluar_ahorro_externo(total: float, cuentas: list[dict]) -> dict:
    """Evalua como repartir `total` entre `cuentas` descritas a mano (por ejemplo las de otra persona).

    FUNCION PURA: no lee ni escribe la base de datos ni ningun archivo; todo lo que necesita llega por
    argumento. Cada cuenta es un dict con `cuenta`, `tasa_base` (% anual) y, opcionalmente,
    `monto_umbral`, `tasa_premium` y `abono_mensual`. Se ignoran las cuentas sin nombre o con tasa 0.

    Devuelve el reparto optimo, su ganancia anual y la comparacion contra dejar todo en una sola cuenta
    (la mejor de ellas). No considera costos mensuales de planes ni la disponibilidad del dinero.
    """
    if not total or total <= 0:
        raise ValueError("El monto a repartir debe ser mayor que 0.")
    config = {}
    for c in cuentas:
        nombre = (c.get("cuenta") or "").strip()
        tasa = c.get("tasa_base") or 0
        if not nombre or tasa <= 0:
            continue
        umbral, premium = c.get("monto_umbral"), c.get("tasa_premium")
        tiene_tramo = umbral is not None and premium is not None and umbral > 0
        config[nombre] = {
            "tasa_base": float(tasa),
            "monto_umbral": float(umbral) if tiene_tramo else None,
            "tasa_premium": float(premium) if tiene_tramo else None,
            "costo_mensual": None,
            "abono_mensual": bool(c.get("abono_mensual")),
        }
    if not config:
        raise ValueError("Falta al menos una cuenta con nombre y tasa mayor que 0.")

    reparto = optimizar_asignacion(total, config)
    ganancia_optima = sum(r["ganancia"] for r in reparto)
    todo_en_una = {n: calcular_ganancia_anual(total, cfg) for n, cfg in config.items()}
    mejor_cuenta = max(todo_en_una, key=todo_en_una.get)
    return {
        "reparto": reparto,
        "ganancia_optima": ganancia_optima,
        "mejor_cuenta_unica": mejor_cuenta,
        "ganancia_mejor_unica": todo_en_una[mejor_cuenta],
        "diferencia": ganancia_optima - todo_en_una[mejor_cuenta],
    }
