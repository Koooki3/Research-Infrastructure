"""Small Python proposals for the exact Gaussian integration study."""


UNIFORM = '''def solve(request):
    count = request["steps"]
    return [[i / count for i in range(count + 1)] for _ in request["scales"]]
'''

ANGLE = '''import math

def solve(request):
    count = request["steps"]
    meshes = []
    for scale in request["scales"]:
        values = [0.0]
        for index in range(1, count):
            tangent = math.tan(math.pi * index / (2 * count))
            values.append(tangent / (scale + tangent))
        meshes.append([*values, 1.0])
    return meshes
'''

HALF_BLEND = ANGLE.replace('values.append(tangent / (scale + tangent))',
                           'values.append((index / count + tangent / (scale + tangent)) / 2)')

INVALID = '''def solve(request):
    return [[0, 1]] * len(request["scales"])
'''
