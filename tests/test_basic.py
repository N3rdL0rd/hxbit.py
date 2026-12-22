import copy
import pytest
from io import BytesIO
from hxbit import HXSFile
from hxbit.core import Obj, PropType, PropTypeDesc, TypeDef, Empty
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


@pytest.mark.parametrize("save", save_dirs)
def test_added_objects_get_uids_unused_by_the_whole_save(save: str):
    chunks = [HXSFile.from_path(path, shims="deadcells") for path in sorted(glob(f"{save}/*.bin"))]
    used = {uid for hxs in chunks for uid in hxs.objects}
    for hxs in chunks:
        before = classes_by_uid(hxs)
        items = object_list(hxs)
        items.append(copy.copy(items[0]))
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
        again = classes_by_uid(HXSFile.from_bytes(edited.serialise(), shims="deadcells"))
        assert after.items() <= again.items()
        assert set(again) - set(after) and not (set(again) - set(after)) & used
        used |= set(again)


def prop_type(kind: PropTypeDesc.Kind, inner: PropType | None = None) -> PropType:
    prop = PropType()
    prop.kind = PropTypeDesc(kind.value)
    prop.defn = Empty()
    if inner is not None:
        prop.defn = TypeDef()
        prop.defn.type = inner
    return prop


@pytest.mark.parametrize("kind", [PropTypeDesc.Kind.PAlias, PropTypeDesc.Kind.PAliasCDB, PropTypeDesc.Kind.PNoSave])
def test_wrapper_types_are_written_as_read(kind: PropTypeDesc.Kind):
    hxs = HXSFile()
    wrapped = prop_type(kind, prop_type(PropTypeDesc.Kind.PString))
    hxs._write_value(wrapped, "abc")
    assert hxs._read_value(BytesIO(hxs.buffer.getvalue()), wrapped) == "abc"


def enum_prop_type(name: str) -> PropType:
    return HXSFile()._create_proptype_from_shim({"type": "Enum", "name": name})


@pytest.mark.parametrize(
    "value",
    [
        "Elite",
        "Enum<Other>(0)",
        "Enum<E>(-1)",
        "Enum<E>(1)",  # takes arguments
        {"__enum__": "Other", "constructor": 1, "name": "B", "args": [1]},
        {"__enum__": "E", "constructor": 1, "name": "A", "args": [1]},
        {"__enum__": "E", "constructor": 1, "name": "B", "args": []},
        {"__enum__": "E", "constructor": 2, "name": "B", "args": [1]},
    ],
)
def test_unencodable_enum_values_are_rejected(value):
    hxs = HXSFile()
    hxs.enum_shims = {"E": [{"name": "A", "args": []}, {"name": "B", "args": [{"type": "Int"}]}]}
    with pytest.raises(ValueError):
        hxs._write_value(enum_prop_type("E"), value)


@pytest.mark.parametrize(
    "value", [None, "Enum<E>(0)", "Enum<E>(7)", {"__enum__": "E", "constructor": 1, "name": "B", "args": [5]}]
)
def test_enum_values_round_trip(value):
    hxs = HXSFile()
    hxs.enum_shims = {"E": [{"name": "A", "args": []}, {"name": "B", "args": [{"type": "Int"}]}]}
    hxs._write_value(enum_prop_type("E"), value)
    assert hxs._read_value(BytesIO(hxs.buffer.getvalue()), enum_prop_type("E")) == value


@pytest.mark.parametrize(
    "kind,inner,value",
    [
        (PropTypeDesc.Kind.PBool, None, "false"),
        (PropTypeDesc.Kind.PBool, None, None),
        (PropTypeDesc.Kind.PBool, None, 2),
        (PropTypeDesc.Kind.PArray, PropTypeDesc.Kind.PString, "abc"),
        (PropTypeDesc.Kind.PVector, PropTypeDesc.Kind.PString, {"abc": 1}),
    ],
)
def test_values_of_the_wrong_type_are_rejected(kind, inner, value):
    hxs = HXSFile()
    with pytest.raises(ValueError):
        hxs._write_value(prop_type(kind, inner and prop_type(inner)), value)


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
