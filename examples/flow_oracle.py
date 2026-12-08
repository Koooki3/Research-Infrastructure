"""Independent fixed-NFE oracle for an exact Gaussian flow-matching field."""
import math
import random


def request(dataset, seed):
    rng = random.Random(seed)
    scales = [math.exp(rng.uniform(math.log(low), math.log(high)))
              for low, high in dataset["bands"] for _ in range(dataset["per_band"])]
    return {"steps": dataset["steps"], "scales": scales}


def integrate(scale, mesh):
    def drift(time):
        weight = 1.0 - time
        return (time * scale**2 - weight) / (weight**2 + (time * scale)**2)

    point = 1.0
    for left, right in zip(mesh[:-1], mesh[1:], strict=True):
        dt = right - left
        point += dt * drift(left + dt / 2) * (point + dt * drift(left) * point / 2)
    # Applied to a standard Gaussian, this scalar linear map produces sigma=abs(point).
    return abs(point)


def score_response(response, dataset, seed):
    task = request(dataset, seed)
    if not isinstance(response, list) or len(response) != len(task["scales"]):
        raise ValueError("candidate must provide one mesh per scale")
    errors = []
    for scale, mesh in zip(task["scales"], response, strict=True):
        if (not isinstance(mesh, list) or len(mesh) != task["steps"] + 1
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in mesh)
                or mesh[0] != 0 or mesh[-1] != 1 or any(left >= right for left, right in zip(mesh[:-1], mesh[1:]))):
            raise ValueError("mesh must be strictly increasing on [0,1] at the frozen NFE")
        errors.append(((integrate(scale, mesh) - scale) / scale) ** 2)
    return math.fsum(errors) / len(errors)
