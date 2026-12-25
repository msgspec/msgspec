import copy
import gc

from msgspec import defstruct


def test_copy_while_container_is_stored(race):
    """A copy that holds a container is tracked by the GC."""
    Ex = defstruct("Ex", ["x"])
    shared = [Ex(1)]
    container = []

    def mutate():
        shared[0].x = container

    def check():
        shared[0] = obj = Ex(1)
        copied = copy.copy(obj)
        assert copied.x == 1 or gc.is_tracked(copied)

    race(mutate, check, checkers=2, iterations=500_000)
