"""The seed corpus's Python half: branches, a loop, a boolean chain and a one-line def."""


def classify(score, late):
    if score >= 90:
        grade = "A"
    elif score >= 75:
        grade = "B"
    else:
        grade = "C"
    if late and grade != "C":
        grade = grade + "-"
    return grade


def total(values, cap):
    result = 0
    for value in values:
        if value < 0:
            continue
        result += min(value, cap)
    return result


def valid(name):
    return bool(name) and name.isidentifier() and not name.startswith("_")


def twice(x): return x * 2


def unused(flag):
    if flag:
        return 1
    return 0


def band_of(score, curve):
    if curve > 10:
        curve = 10
    if score + curve >= 90:
        return 'top'
    if score + curve >= 50:
        return 'middle'
    if score < 0:
        return 'invalid'
    return 'bottom'


def idle(x):
    if x:
        return 1
    return 0
