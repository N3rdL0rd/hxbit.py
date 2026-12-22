import copy
import pytest
from hxbit import HXSFile
from hxbit.core import Obj
from glob import glob

test_files = glob("tests/hxs/*/*.bin", recursive=True)
save_dirs = glob("tests/hxs/*")


def walk(value, seen):
    """Yields every list and Obj reachable from `value` exactly once."""
    if isinstance(value, (Obj, list, dict)):
        if id(value) in seen:
            return
        seen.add(id(value))
        if not isinstance(value, dict):
            yield value
        children = value.fields.values() if isinstance(value, Obj) else value
        if isinstance(value, dict):
            children = value.values()
        for child in children:
            yield from walk(child, seen)


def object_list(hxs: HXSFile) -> list:
    """The first list of objects in the graph."""
    return next(v for v in walk(hxs.roots, set()) if v is not hxs.roots and isinstance(v, list) and v and isinstance(v[0], Obj))


def classes_by_uid(hxs: HXSFile) -> dict[int, str]:
    return {uid: obj.schema.classdef.name.value for uid, obj in hxs.objects.items()}


@pytest.mark.parametrize("path", test_files)
def test_reencode_from_object_graph(path: str):
    with open(path, "rb") as f:
        data = f.read()
    hxs = HXSFile.from_bytes(data, shims="deadcells")
    hxs.raw_object_data = None
    assert hxs.serialise() == data


@pytest.mark.parametrize("save", save_dirs)
def test_added_objects_get_uids_unused_by_the_whole_save(save: str):
    chunks = [HXSFile.from_path(path, shims="deadcells") for path in sorted(glob(f"{save}/*.bin"))]
    used = {uid for hxs in chunks for uid in hxs.objects}
    for hxs in chunks:
        before = classes_by_uid(hxs)
        items = object_list(hxs)
        items.append(copy.copy(items[0]))
        hxs.raw_object_data = None
        edited = HXSFile.from_bytes(hxs.serialise(), shims="deadcells")
        assert edited.object_parse_error is None

        after = classes_by_uid(edited)
        assert before.items() <= after.items()
        added = set(after) - set(before)
        assert added and not added & used
        used |= added

        # A second edit of the saved result must not reuse the first one's UIDs.
        items = object_list(edited)
        items.append(copy.copy(items[0]))
        edited.raw_object_data = None
        again = classes_by_uid(HXSFile.from_bytes(edited.serialise(), shims="deadcells"))
        assert after.items() <= again.items()
        assert set(again) - set(after) and not (set(again) - set(after)) & used
        used |= set(again)


def test_null_root_is_not_dropped():
    path = "tests/hxs/dcsteam/Bit_00_S_User_steam.bin"
    with open(path, "rb") as f:
        data = f.read() + b"\x00"
    hxs = HXSFile.from_bytes(data, shims="deadcells")
    assert hxs.object_parse_error is not None
    assert hxs.serialise() == data


@pytest.mark.parametrize("path", test_files)
def test_reser_basic(path: str):
    with open(path, "rb") as f:
        code = HXSFile().deserialise(f)
        f.seek(0)
        if not f.read() == code.serialise():
            # find 1st non-matching byte
            ser = code.serialise()
            f.seek(0)
            c = 0
            msg = ""
            while True:
                a = f.read(1)
                b = ser[c : c + 1]
                t = f.tell() - 1
                if a != b:
                    msg = f"First mismatch at {hex(t)}: {a!r} != {b!r}"
                    print(msg)
                    break
                c += 1
            assert False, "Failed matching reser: " + msg
