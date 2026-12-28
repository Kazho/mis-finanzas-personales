"""Una devolucion de tarjeta no es un pago: descuenta gasto, conserva su glosa y no se duplica al recargar."""
import datetime
import unittest
from contextlib import contextmanager
from unittest import mock

import pandas as pd

from src import cuentas
from src.conciliacion import CATEGORIA_TRASPASO, conciliar_traspasos
from src.dedupe import hash_transaccion
from src.fuentes.archivo import lote_desde_resultado
from src.ingesta import guardar_lote
from src.parser_tarjeta_credito import parse_tarjeta_credito
from src.parser_tarjeta_movimientos import _parse_filas_facturado
from tests._bd import bd_en_memoria
from tests.test_parser_tarjeta_movimientos import _filas_nacional

D = datetime.date


def _con_devolucion(total=90000.0):
    filas = _filas_nacional()
    filas[4][1] = total  # monto facturado: 30.000 + 70.000 - 10.000
    filas.append(["", "Total", "12/09/2026", "DEVOLUCION COMERCIO UNO", "", "", "01/01", -10000.0, "", ""])
    return filas


def _devolucion(r):
    return next(t for t in r["transacciones"] if t["descripcion"] == "DEVOLUCION COMERCIO UNO")


def cuentas_get_conn(conn):
    @contextmanager
    def _get_conn():
        yield conn
    return _get_conn


def _guardar(r):
    return guardar_lote(lote_desde_resultado(r, "estado.xls", banco="Banco X"))


class DevolucionXlsTest(unittest.TestCase):
    def test_abono_con_su_glosa_y_cuadratura_neta(self):
        r = _parse_filas_facturado(_con_devolucion())
        d = _devolucion(r)
        self.assertEqual((d["monto_cargo"], d["monto_abono"]), (0.0, 10000.0))
        self.assertTrue(r["cuadratura_ok"])
        self.assertFalse(_parse_filas_facturado(_con_devolucion(total=100000.0))["cuadratura_ok"])

    def test_no_se_neutraliza_como_pago(self):
        r = _parse_filas_facturado(_con_devolucion())
        df = pd.DataFrame(r["transacciones"]).assign(
            id=lambda x: range(len(x)), cuenta="TC", tipo="tarjeta", moneda="CLP", categoria="Sin categoria")
        df["fecha"] = pd.to_datetime(df["fecha"])
        out = conciliar_traspasos(df)
        self.assertEqual(out.loc[out["descripcion"] == "DEVOLUCION COMERCIO UNO", "categoria"].iloc[0], "Sin categoria")
        self.assertIn(CATEGORIA_TRASPASO, set(out["categoria"]))  # el pago si sigue neutro

    def test_recargar_corrige_lo_guardado_como_pago_sin_duplicar(self):
        for manual, esperada in ((0, "Sin categoria"), (1, "Mi categoria")):
            r = _parse_filas_facturado(_con_devolucion())
            d = _devolucion(r)
            with bd_en_memoria() as conn:
                _guardar(r)
                # Como quedaba antes del cambio: glosa de pago y su huella antigua.
                conn.execute(
                    "UPDATE transacciones SET descripcion = ?, hash_dedupe = ?, categoria = ?, categoria_manual = ? "
                    "WHERE descripcion = 'DEVOLUCION COMERCIO UNO'",
                    ("PAGO TARJETA DE CREDITO (DEVOLUCION COMERCIO UNO)", d["hash_anterior"],
                     "Mi categoria" if manual else "Pago tarjeta de credito", manual),
                )
                res = _guardar(r)
                again = _guardar(r)
                filas = conn.execute("SELECT descripcion, categoria FROM transacciones WHERE monto_abono = 10000").fetchall()
            self.assertEqual((res.nuevas, res.actualizadas), (0, 1))
            self.assertEqual((again.nuevas, again.actualizadas), (0, 0))
            self.assertEqual([(f["descripcion"], f["categoria"]) for f in filas], [("DEVOLUCION COMERCIO UNO", esperada)])


def _parse_pdf(*lineas, total="20.000"):
    texto = "\n".join([
        "XXXX XXXX XXXX 1234", "PERIODO FACTURADO 23/08/2026 22/09/2026", f"1. TOTAL OPERACIONES $ {total}",
        "2. PERIODO ACTUAL", *lineas,
    ])
    pdf = mock.MagicMock()
    pdf.__enter__.return_value.pages = [mock.Mock(extract_text=lambda: texto)]
    with mock.patch("src.parser_tarjeta_credito.pdfplumber.open", return_value=pdf):
        return parse_tarjeta_credito("x.pdf")


class DevolucionPdfTest(unittest.TestCase):
    def test_estado_de_cuenta_separa_pago_y_devolucion(self):
        r = _parse_pdf("28/08/2026 PAGO PESOS TEF $ -80.000", "10/09/2026 COMERCIO UNO $ 30.000",
                       "12/09/2026 DEVOLUCION COMERCIO UNO $ -10.000")
        por_glosa = {t["descripcion"]: t for t in r["transacciones"]}
        self.assertEqual(por_glosa["DEVOLUCION COMERCIO UNO"]["monto_abono"], 10000.0)
        self.assertIn("PAGO TARJETA DE CREDITO (MONTO CANCELADO)", por_glosa)
        self.assertEqual(
            por_glosa["DEVOLUCION COMERCIO UNO"]["hash_anterior"],
            hash_transaccion("TC-1234", D(2026, 9, 12), "PAGO TARJETA DE CREDITO (MONTO CANCELADO)", 0.0, 10000.0, None),
        )
        self.assertTrue(r["cuadratura_ok"])

    def test_recargar_con_pago_igual_a_la_devolucion_no_duplica(self):
        r = _parse_pdf("12/09/2026 DEVOLUCION COMERCIO UNO $ -10.000", "12/09/2026 MONTO CANCELADO $ -10.000")
        antigua = "PAGO TARJETA DE CREDITO (MONTO CANCELADO)"
        with bd_en_memoria() as conn:
            _guardar(r)
            conn.execute("DELETE FROM transacciones")
            cuenta = conn.execute("SELECT id FROM cuentas").fetchone()[0]
            # Como quedaban antes: dos filas identicas, distinguidas solo por el numero de repeticion.
            for glosa_hash in (antigua, antigua + " #2"):
                conn.execute(
                    "INSERT INTO transacciones (cuenta_id, fecha, descripcion, monto_abono, hash_dedupe) VALUES (?, ?, ?, ?, ?)",
                    (cuenta, "2026-09-12", antigua, 10000.0,
                     hash_transaccion("TC-1234", D(2026, 9, 12), glosa_hash, 0.0, 10000.0, None)),
                )
            for _ in range(2):
                _guardar(r)
            glosas = sorted(f[0] for f in conn.execute("SELECT descripcion FROM transacciones"))
        self.assertEqual(glosas, ["DEVOLUCION COMERCIO UNO", antigua])


class DevolucionPorFacturarTest(unittest.TestCase):
    def test_no_cuenta_como_pago_de_la_tarjeta(self):
        r = _parse_filas_facturado(_con_devolucion())
        with bd_en_memoria() as conn:
            _guardar(r)
            conn.execute("UPDATE transacciones SET estado = 'por_facturar'")
            with mock.patch.object(cuentas, "get_conn", cuentas_get_conn(conn)), \
                    mock.patch.object(cuentas, "_resumen_tarjeta", side_effect=lambda estados, prov: prov):
                (cuenta,) = cuentas.listar_cuentas()
        self.assertEqual((cuenta["tc"]["compras"], cuenta["tc"]["pagos"]), (90000.0, 80000.0))


if __name__ == "__main__":
    unittest.main()
