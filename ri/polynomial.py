"""Check bounded integer polynomial identities by exact coefficient comparison."""
from __future__ import annotations

from dataclasses import dataclass

from .contracts import RIError

Monomial = tuple[int, ...]
Polynomial = dict[Monomial, int]
MAX_DEGREE = 32
MAX_TERMS = 256
MAX_NODES = 192


def _add_term(result: Polynomial, powers: Monomial, coefficient: int) -> None:
    combined = result.get(powers, 0) + coefficient
    if combined.bit_length() > 256 or sum(powers) > MAX_DEGREE:
        raise RIError("polynomial certificate exceeds degree or coefficient budget")
    if combined:
        result[powers] = combined
    else:
        result.pop(powers, None)
    if len(result) > MAX_TERMS:
        raise RIError("polynomial certificate exceeds term budget")


def _multiply(left: Polynomial, right: Polynomial) -> Polynomial:
    output: Polynomial = {}
    for left_powers, left_coefficient in left.items():
        for right_powers, right_coefficient in right.items():
            powers = tuple(a + b for a, b in zip(left_powers, right_powers, strict=True))
            _add_term(output, powers, left_coefficient * right_coefficient)
    return output


@dataclass
class _Normalizer:
    variables: tuple[str, ...]
    remaining: int = MAX_NODES

    def constant(self, value: int) -> Polynomial:
        return {(0,) * len(self.variables): value} if value else {}

    def normalize(self, expression: object, depth: int = 0) -> Polynomial:
        self.remaining -= 1
        if depth > 16 or self.remaining < 0:
            raise RIError("polynomial certificate exceeds expression budget")
        if isinstance(expression, int) and not isinstance(expression, bool) and abs(expression) <= 1_000_000:
            return self.constant(expression)
        if isinstance(expression, str) and expression in self.variables:
            return {tuple(int(variable == expression) for variable in self.variables): 1}
        if not isinstance(expression, list) or len(expression) < 2:
            raise RIError("invalid polynomial expression")
        op, *arguments = expression
        if op == "add":
            total: Polynomial = {}
            for item in arguments:
                for powers, coefficient in self.normalize(item, depth + 1).items():
                    _add_term(total, powers, coefficient)
            return total
        if op == "mul":
            product = self.constant(1)
            for item in arguments:
                product = _multiply(product, self.normalize(item, depth + 1))
            return product
        if op == "pow" and len(arguments) == 2:
            base, exponent = arguments
            if not isinstance(exponent, int) or isinstance(exponent, bool) or not 0 <= exponent <= 8:
                raise RIError("polynomial exponent must be an integer in [0, 8]")
            base_terms = self.normalize(base, depth + 1)
            power = self.constant(1)
            for _ in range(exponent):
                power = _multiply(power, base_terms)
            return power
        if op == "diff" and len(arguments) == 2 and arguments[0] in self.variables:
            index = self.variables.index(arguments[0])
            derivative: Polynomial = {}
            for powers, coefficient in self.normalize(arguments[1], depth + 1).items():
                degree = powers[index]
                if degree:
                    reduced = (*powers[:index], degree - 1, *powers[index + 1:])
                    _add_term(derivative, reduced, degree * coefficient)
            return derivative
        raise RIError("unknown or malformed polynomial operator")


def check_identity(certificate: object) -> dict[str, object]:
    import re

    if not isinstance(certificate, dict) or set(certificate) != {"variables", "lhs", "rhs"}:
        raise RIError("polynomial certificate requires variables, lhs and rhs")
    variables = certificate["variables"]
    if (not isinstance(variables, list) or not 1 <= len(variables) <= 8
            or any(not isinstance(item, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,15}", item)
                   for item in variables) or len(set(variables)) != len(variables)):
        raise RIError("polynomial variables must be 1 to 8 distinct ASCII identifiers")
    normalizer = _Normalizer(tuple(variables))
    left = normalizer.normalize(certificate["lhs"])
    right = normalizer.normalize(certificate["rhs"])
    if left != right:
        raise RIError("polynomial identity is false")
    return {"variables": variables, "lhs": certificate["lhs"], "rhs": certificate["rhs"],
            "normal_form": [[list(powers), coefficient] for powers, coefficient in sorted(left.items())]}
