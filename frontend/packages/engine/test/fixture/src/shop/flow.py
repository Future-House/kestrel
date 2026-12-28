import yaml

from shop import clean
from shop.shapes import Square
from shop.stock.steps import load as read_in, save

REGISTRY = {"save": save}


def run(path, sink):
    rows = clean(read_in(path))
    Square().finish()
    sink(rows)
    yaml.safe_dump(rows)
    return REGISTRY["save"](rows)


def outer():
    # A comment
    # on two lines.
    def inner():
        return run("a.txt", print)

    return inner()


def size(square: Square):
    return square.side + len("text")
