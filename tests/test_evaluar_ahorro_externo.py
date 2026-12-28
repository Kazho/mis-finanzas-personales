import unittest
from unittest import mock

from src import proyeccion
from src.proyeccion import evaluar_ahorro_externo

CUENTAS = [
    {"cuenta": "A", "tasa_base": 6.0},
    {"cuenta": "B", "tasa_base": 9.0, "monto_umbral": 1_000_000, "tasa_premium": 3.0},
    {"cuenta": "C", "tasa_base": 5.0},
]


def _sin_bd(*a, **k):
    raise AssertionError("evaluar_ahorro_externo no debe tocar la base de datos")


class EvaluarAhorroExternoTest(unittest.TestCase):
    def test_reparto_cuadra_y_no_pierde_contra_una_sola_cuenta(self):
        with mock.patch.object(proyeccion, "get_conn", _sin_bd):
            r = evaluar_ahorro_externo(3_000_000, CUENTAS)
        self.assertAlmostEqual(sum(x["monto_asignado"] for x in r["reparto"]), 3_000_000)
        self.assertGreaterEqual(r["diferencia"], -1e-6)
        # Primero llena el tramo de B hasta su tope (mejor tasa) y el resto va a A.
        por_cuenta = {x["cuenta"]: x["monto_asignado"] for x in r["reparto"]}
        self.assertAlmostEqual(por_cuenta["B"], 1_000_000)
        self.assertAlmostEqual(por_cuenta["A"], 2_000_000)

    def test_ignora_filas_incompletas_y_exige_una_valida(self):
        r = evaluar_ahorro_externo(100_000, [{"cuenta": "", "tasa_base": 5}, {"cuenta": "X", "tasa_base": 0}, CUENTAS[0]])
        self.assertEqual([x["cuenta"] for x in r["reparto"]], ["A"])
        with self.assertRaises(ValueError):
            evaluar_ahorro_externo(100_000, [{"cuenta": "X", "tasa_base": 0}])
        with self.assertRaises(ValueError):
            evaluar_ahorro_externo(0, CUENTAS)


if __name__ == "__main__":
    unittest.main()
