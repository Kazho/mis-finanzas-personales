"""Evaluar ahorro para otra persona -- optimiza un reparto SIN guardar nada.

Parte con tus cuentas y tasas cargadas (solo lectura), que se pueden editar o quitar para evaluar a
otra persona. Todo vive en memoria de esta pestaña: no se escribe en la base, en archivos ni en
`app.storage`, y se pierde al cerrar o recargar."""
import pandas as pd
from nicegui import ui

from src.formato import clp
from src.proyeccion import evaluar_ahorro_externo, listar_config
from src.ui_nicegui.components import banner, tabla, tarjeta, texto_muted
from src.ui_nicegui.layout import layout


def _fila(cuenta="", tasa_base=None, monto_umbral=None, tasa_premium=None, abono_mensual=False) -> dict:
    return {"cuenta": cuenta, "tasa_base": tasa_base, "monto_umbral": monto_umbral,
            "tasa_premium": tasa_premium, "abono_mensual": abono_mensual}


def _filas_cargadas() -> list[dict]:
    """Copia en memoria de tus cuentas con tasa (solo lectura: nada de lo que se edite vuelve a la base)."""
    return [
        _fila(cuenta, cfg.get("tasa_base"), cfg.get("monto_umbral"), cfg.get("tasa_premium"), bool(cfg.get("abono_mensual")))
        for cuenta, cfg in sorted(listar_config().items())
        if cfg.get("tasa_base")
    ]


@ui.page("/evaluar-otra-persona")
def pagina():
    with layout("/evaluar-otra-persona"):
        ui.label("Evaluar ahorro para otra persona").classes("text-2xl font-bold")
        banner("info", "**No se guarda nada.** Lo que escribas aqui vive solo en esta pestaña y se pierde al cerrarla o recargarla.")
        texto_muted(
            "Parte con tus cuentas y tasas ya cargadas. Quita las tuyas (o usa 'Empezar en blanco') y escribe las de la "
            "otra persona; los cambios no modifican tus datos."
        )

        filas: list[dict] = _filas_cargadas()
        estado = {"total": 1_000_000.0}

        @ui.refreshable
        def resultado():
            try:
                r = evaluar_ahorro_externo(estado["total"] or 0, filas)
            except ValueError as e:
                texto_muted(str(e))
                return
            detalle = ", ".join(f"**{clp(x['monto_asignado'])}** en **{x['cuenta']}**" for x in r["reparto"])
            banner("success", f"Reparto sugerido: {detalle}. Ganancia estimada en 1 año: **{clp(r['ganancia_optima'])}**.")
            if r["diferencia"] > 1:
                ui.label(
                    f"Son {clp(r['diferencia'])} mas que dejar todo en {r['mejor_cuenta_unica']} ({clp(r['ganancia_mejor_unica'])})."
                )
            else:
                ui.label(f"Dejar todo en {r['mejor_cuenta_unica']} rinde lo mismo que el reparto.")
            df = pd.DataFrame(r["reparto"])
            df["monto_asignado"] = df["monto_asignado"].apply(clp)
            df["ganancia"] = df["ganancia"].apply(clp)
            tabla(df, {"cuenta": "Cuenta", "monto_asignado": "Monto sugerido", "ganancia": "Ganancia en 1 año"})
            texto_muted(
                "Limites: no considera costos mensuales de planes ni que tan disponible este el dinero (plazos, "
                "retiros), y las tasas son las que escribiste: confirma las condiciones reales antes de mover plata."
            )

        @ui.refreshable
        def editor():
            for fila in list(filas):
                with ui.row().classes("w-full items-end gap-2"):
                    ui.input("Cuenta").bind_value(fila, "cuenta").on_value_change(resultado.refresh).classes("w-40")
                    ui.number("Tasa anual %", min=0.0, step=0.1, format="%.2f").bind_value(fila, "tasa_base").on_value_change(resultado.refresh).classes("w-32")
                    ui.number("Tope (opcional)", min=0.0, step=100000.0, format="%.0f").bind_value(fila, "monto_umbral").on_value_change(resultado.refresh).classes("w-40")
                    ui.number("Tasa sobre el tope %", min=0.0, step=0.1, format="%.2f").bind_value(fila, "tasa_premium").on_value_change(resultado.refresh).classes("w-40")
                    ui.checkbox("Abona mensual").bind_value(fila, "abono_mensual").on_value_change(resultado.refresh)
                    ui.button(icon="delete", on_click=lambda f=fila: _quitar(f)).props("flat round color=negative").tooltip("Quitar esta cuenta")
            if not filas:
                texto_muted("Sin cuentas: agrega las de la otra persona.")

        def _quitar(fila):
            filas.remove(fila)
            editor.refresh()
            resultado.refresh()

        def _agregar():
            filas.append(_fila())
            editor.refresh()

        def _en_blanco():
            filas.clear()
            filas.append(_fila())
            editor.refresh()
            resultado.refresh()

        def _restaurar():
            filas[:] = _filas_cargadas()
            editor.refresh()
            resultado.refresh()

        with tarjeta("Monto y cuentas"):
            ui.number("Monto a repartir", min=0.0, step=100000.0, format="%.0f").bind_value(estado, "total").on_value_change(resultado.refresh)
            editor()
            with ui.row().classes("gap-2"):
                ui.button("Agregar cuenta", icon="add", on_click=_agregar).props("flat")
                ui.button("Empezar en blanco", icon="person_add", on_click=_en_blanco).props("flat")
                ui.button("Volver a mis cuentas", icon="restore", on_click=_restaurar).props("flat")

        with tarjeta("Resultado"):
            resultado()
