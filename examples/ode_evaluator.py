"""Error-cost objective for methods integrating damped oscillators."""
import math
import random


def score(config, dataset, seed):
    if set(config) != {"method", "steps"}:
        raise ValueError("candidate only controls method and steps")
    method, steps = config["method"], config["steps"]
    stages = {"euler": 1, "heun": 2, "rk4": 4}
    if method not in stages or type(steps) is not int or not 4 <= steps <= 128:
        raise ValueError("invalid numerical integration configuration")
    if stages[method] * steps > dataset.get("max_nfe", 512):
        raise ValueError("candidate exceeds the frozen derivative evaluation budget")
    rng = random.Random(seed)
    error = 0.0
    for _ in range(dataset["systems_per_seed"]):
        damping = rng.uniform(0.05, 0.6)
        frequency = rng.uniform(1.2, 6.0)
        duration = rng.uniform(0.75, 2.5)
        coefficient = complex(-damping, frequency)
        value = complex(rng.uniform(-1, 1), rng.uniform(-1, 1))
        angle = frequency * duration
        expected = value * math.exp(-damping * duration) * complex(math.cos(angle), math.sin(angle))
        step = duration / steps
        for _ in range(steps):
            first = coefficient * value
            if method == "euler":
                value += step * first
                continue
            if method == "heun":
                second = coefficient * (value + step * first)
                value += step * (first + second) / 2
                continue
            second = coefficient * (value + step * first / 2)
            third = coefficient * (value + step * second / 2)
            fourth = coefficient * (value + step * third)
            value += step * (first + 2 * second + 2 * third + fourth) / 6
        error += abs(value - expected) ** 2
    return error / dataset["systems_per_seed"] + dataset["stage_cost"] * stages[method] * steps
