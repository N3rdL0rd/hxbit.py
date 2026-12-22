import copy
import pytest
from io import BytesIO
from hxbit import HXSFile
from hxbit.core import Obj, PropType, PropTypeDesc, TypeDef, Empty, ClassDef, CLID, Schema, String
from hxbit.core import ObjDef, ObjFieldDef, hxbit_hash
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


def one_class_file(name: str, index: int, final: bool = False) -> tuple[HXSFile, Schema]:
    """An HXSFile whose header declares a single class with one Int field, `n`."""
    hxs = HXSFile()
    classdef = ClassDef()
    classdef.name = String(name)
    classdef.clid = CLID(index)
    classdef.crc32.value = 0x1234
    schema = Schema()
    schema.clid.value = int(final)
    schema.field_names = [String("n")]
    schema.field_types = [prop_type(PropTypeDesc.Kind.PInt)]
    schema.classdef = classdef
    hxs.classdefs = [classdef]
    hxs.schemas = [schema]
    return hxs, schema


def test_interface_refs_store_the_class_index():
    hxs, schema = one_class_file("Foo", index=7, final=True)
    obj = Obj(schema, hxs)
    obj.fields = {"n": 5}
    interface = prop_type(PropTypeDesc.Kind.PSerInterface)
    hxs._write_value(interface, obj)
    # uid, big-endian class index (not the name hash), body
    assert hxs.buffer.getvalue() == bytes([1, 0, 7, 5])
    assert hxs._read_value(BytesIO(hxs.buffer.getvalue()), interface).fields == {"n": 5}


def test_object_of_matching_class_from_another_file_can_be_written():
    hxs, schema = one_class_file("Foo", index=7)
    other, other_schema = one_class_file("Foo", index=3)
    obj = Obj(other_schema, other)
    obj.fields = {"n": 5}
    obj.uid = 900
    hxs._write_ref(obj, None)
    # Its UID belongs to the other file, so it gets a new one here.
    assert hxs._read_ref(BytesIO(hxs.buffer.getvalue()), None).uid == 1


def foreign_object(name: str, crc: int) -> Obj:
    other, schema = one_class_file(name, index=7)
    schema.classdef.crc32.value = crc
    return Obj(schema, other)


@pytest.mark.parametrize(
    "value",
    ["Foo", foreign_object("Bar", 0x1234), foreign_object("Foo", 0x9999)],
    ids=["not an object", "class missing from file", "different schema"],
)
def test_objects_the_header_cannot_describe_are_rejected(value):
    hxs, _ = one_class_file("Foo", index=7)
    with pytest.raises(ValueError):
        hxs._write_ref(value, None)


def test_wrong_class_in_a_final_field_is_rejected():
    hxs, schema = one_class_file("Foo", index=7, final=True)
    _, bar = one_class_file("Bar", index=8)
    hxs.classdefs.append(bar.classdef)
    hxs.schemas.append(bar)
    with pytest.raises(ValueError):
        hxs._write_ref(Obj(bar, hxs), schema)


def test_type_shims_do_not_change_the_header():
    name = "tool.bossRush.BossRushData"
    header, schema = one_class_file(name, index=7)
    struct_def = ObjDef()
    for field_name in ("idx", "unlock"):
        field = ObjFieldDef()
        field.name = String(field_name)
        struct_def.fields.append(field)
    untyped = prop_type(PropTypeDesc.Kind.PObj)
    untyped.defn = struct_def
    schema.field_names = [String("unlockedGameMode")]
    schema.field_types = [prop_type(PropTypeDesc.Kind.PArray, untyped)]
    # root uid, class hash, array of one struct {idx: 3, unlock: true}
    data = header.serialise() + bytes([1]) + hxbit_hash(name).to_bytes(2, "big") + bytes([2, 1, 3, 1])

    hxs = HXSFile.from_bytes(data, shims="deadcells")
    assert hxs.obj is not None
    assert hxs.obj.fields == {"unlockedGameMode": [{"idx": 3, "unlock": True}]}
    assert hxs.serialise() == data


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
        data = f.read()
    hxs = HXSFile.from_bytes(data, shims="deadcells")
    # A failed parse writes the raw payload back, which would not test the encoder.
    assert hxs.object_parse_error is None
    ser = hxs.serialise()
    if ser != data:
        mismatch = next((i for i, (a, b) in enumerate(zip(data, ser)) if a != b), min(len(data), len(ser)))
        pytest.fail(f"Re-encoding differs from the input at {mismatch:#x} ({len(data)} -> {len(ser)} bytes)")
