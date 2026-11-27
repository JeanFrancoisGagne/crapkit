def quote(name):
    return f'"{name.replace('"', '""')}"'


def triple_single(name):
    return f'''{name + '''a'b''' + "'"}'''


def triple_double(name):
    return f"""{name + """a"b""" + '"'}"""


def prefixed(name):
    return rf'"{name.replace('"', '""')}"' + F'"{name.replace('"', '""')}"'


def padded(name, width):
    return f'{{{name.replace('"', '""'):>{width}}}}'


def nested(names):
    return f'{f'{names[0]}' + "'"}{", ".join([
        names[1].replace('"', ''),  # a "quoted" name
        names[2],
    ])}'


def chosen(a, b, c):
    return f'{a if b else c.replace('"', '')}'


HEADER = f'"{"a".replace('"', '""')}"'


def after(spec):
    if spec:
        return spec['name']
    return spec["name"]
