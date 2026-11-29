"""Finite, bounded inference of the audited JSON MLP; no framework or persistence."""
from dataclasses import dataclass
from math import fsum, isfinite, tanh
from statistics import stdev

FEATURES = ("B02_mediana", "B03_mediana", "B04_mediana", "B05_mediana", "B06_mediana")
NOTICE = "MLP experimental: no acredita toxicidad, agua segura ni pronóstico futuro."


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError("El modelo y las bandas deben contener números finitos.")
    return float(value)


def vector(value, size):
    if not isinstance(value, list) or len(value) != size:
        raise ValueError("Dimensiones del modelo no válidas.")
    return tuple(number(item) for item in value)


@dataclass(frozen=True)
class Prediction:
    value: float
    dispersion: float
    outside_training_range: bool


class BackpropModel:
    """One tanh hidden layer, linear output, five networks averaged in µg/L."""

    def __init__(self, artifact):
        if (artifact.get("schema") != "aquabloom-mlp-json-v1"
                or artifact.get("features") != list(FEATURES)
                or artifact.get("activation") != "tanh"
                or artifact.get("unit") != "ug/L"
                or artifact.get("postprocessing") != "max(0, mean(raw_member_predictions_in_ug_L))"):
            raise ValueError("Contrato de modelo no compatible.")
        self.version = artifact["version"]
        if not isinstance(self.version, str) or not 1 <= len(self.version) <= 100:
            raise ValueError("Versión de modelo no válida.")
        self.mean = vector(artifact["x_mean"], 5)
        self.scale = vector(artifact["x_scale"], 5)
        self.minimum = vector(artifact["x_min"], 5)
        self.maximum = vector(artifact["x_max"], 5)
        self.y_mean, self.y_scale = number(artifact["y_mean"]), number(artifact["y_scale"])
        if any(s <= 0 for s in self.scale) or self.y_scale <= 0:
            raise ValueError("Escala del modelo no válida.")
        if any(low > high for low, high in zip(self.minimum, self.maximum)):
            raise ValueError("Rangos del modelo no válidos.")
        members = artifact["members"]
        if not isinstance(members, list) or not 1 <= len(members) <= 5:
            raise ValueError("El conjunto admite de una a cinco redes.")
        networks = []
        for member in members:
            weights, biases = member["weights"], member["biases"]
            if len(weights) != 2 or len(biases) != 2:
                raise ValueError("La red debe tener una capa oculta y una salida.")
            hidden = len(biases[0])
            if not 1 <= hidden <= 8 or len(weights[0]) != 5 or len(weights[1]) != hidden:
                raise ValueError("Arquitectura fuera del límite admitido.")
            networks.append((tuple(vector(row, hidden) for row in weights[0]),
                             tuple(vector(row, 1)[0] for row in weights[1]),
                             vector(biases[0], hidden), vector(biases[1], 1)[0]))
        self.networks = tuple(networks)

    def predict(self, bands):
        x = tuple(number(bands[name]) for name in FEATURES)
        if any(abs(v) > 2 for v in x):
            raise ValueError("Las bandas requieren reflectancia BOA, no valores digitales sin escalar.")
        z = tuple((v - m) / s for v, m, s in zip(x, self.mean, self.scale))
        values = []
        for weights, output, bias, intercept in self.networks:
            hidden = [tanh(fsum(z[i] * weights[i][j] for i in range(5)) + bias[j])
                      for j in range(len(bias))]
            value = (fsum(h * w for h, w in zip(hidden, output)) + intercept) * self.y_scale + self.y_mean
            if not isfinite(value):
                raise ValueError("El modelo produjo un resultado no finito.")
            values.append(value)
        return Prediction(max(0.0, fsum(values) / len(values)),
                          stdev(values) if len(values) > 1 else 0.0,
                          any(v < low or v > high for v, low, high in zip(x, self.minimum, self.maximum)))
