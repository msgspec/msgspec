import copy
import gc

import pytest

from msgspec import defstruct
from msgspec.structs import force_setattr


@pytest.mark.parametrize("set_field", [setattr, force_setattr])
def test_set_container_on_untracked_struct(race, set_field):
    """Threads may store the first container in the same struct at once."""
    Ex = defstruct("Ex", ["x"])
    shared = [Ex(1)]
    assert not gc.is_tracked(shared[0])

    def mutate():
        set_field(shared[0], "x", [])

    def check():
        shared[0] = obj = Ex(1)
        set_field(obj, "x", [])
        assert gc.is_tracked(obj)

    race(mutate, check, mutators=3, iterations=1_000_000)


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


def test_read_dict_of_untracked_struct(race):
    """Threads may read the ``__dict__`` of the same new struct at once."""
    Ex = defstruct("Ex", ["x"], dict=True)
    shared = [Ex(1)]
    assert not gc.is_tracked(shared[0])

    def mutate():
        vars(shared[0])

    def check():
        shared[0] = obj = Ex(1)
        vars(obj)
        assert gc.is_tracked(obj)

    race(mutate, check, mutators=3, iterations=1_000_000)
