import unittest

import pandas as pd

from src.analisis_gastos import resumen_mes
from src.conciliacion import CATEGORIA_TRASPASO


def _df(*filas):
    df = pd.DataFrame(filas, columns=["fecha", "categoria", "monto_cargo", "monto_abono"])
    df["fecha"] = pd.to_datetime(df["fecha"])
    return df


class ResumenMesTest(unittest.TestCase):
    def test_cifras_y_corte_al_mismo_dia(self):
        r = resumen_mes(_df(
            ("2026-11-01", "Ingreso", 0, 1000),
            ("2026-11-05", "Transporte", 100, 0),
            ("2026-11-25", "Transporte", 999, 0),  # despues del dia de corte: no se compara
            ("2026-12-01", "Ingreso", 0, 1200),
            ("2026-12-02", "Transporte", 300, 0),
            ("2026-12-03", "Transporte", 0, 50),  # reembolso: descuenta gasto, no es ingreso
            ("2026-12-04", "Ahorro", 200, 0),
            ("2026-12-10", CATEGORIA_TRASPASO, 0, 5000),
        ))
        self.assertEqual(r["actual"], {"entro": 1200, "salio": 250, "ahorrado": 200, "quedo": 750})
        self.assertEqual(r["anterior"], {"entro": 1000, "salio": 100, "ahorrado": 0, "quedo": 900})

    def test_fin_de_mes_compara_el_anterior_completo(self):
        r = resumen_mes(_df(("2026-10-31", "Transporte", 70, 0), ("2026-11-30", "Transporte", 10, 0)))
        self.assertEqual(r["anterior"]["salio"], 70)

    def test_un_solo_mes_o_mes_anterior_sin_datos(self):
        self.assertIsNone(resumen_mes(_df(("2026-12-01", "Transporte", 10, 0)))["anterior"])
        self.assertIsNone(resumen_mes(_df(("2026-09-01", "Transporte", 10, 0), ("2026-12-01", "Transporte", 10, 0)))["anterior"])
        self.assertIsNone(resumen_mes(_df()))


if __name__ == "__main__":
    unittest.main()
