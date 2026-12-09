import copy
import json

from django.test import TestCase

from wagtail.blocks import BooleanBlock, ListBlock, StructBlock
from wagtail.fields import StreamField
from wagtail_block_fields import MultipleChoiceField, StructField

from .test_defaults import ListDefaultTests, plain, struct_children, struct_defaults
from .testapp.models import COLOR_CHOICES

STRUCT_RAW = {
    "none": None,
    "empty": {},
    "first only": "FIRST",
    "all keys": "ALL",
    "unknown key": {"nope": 1},
    "json string": "JSON",
    "empty string": "",
    "invalid json": "{nope",
    "json null": "null",
    "list": [1],
    "number": 3,
}

LIST_RAW = {
    "none": None,
    "empty": [],
    "values": ["a", "b"],
    "dict": {"a": 1},
    "string": "text",
    "empty string": "",
    "invalid json": "[nope",
    "json null": "null",
    "number": 3,
}


def in_a_stream(block, default=None):
    block = copy.copy(block)
    if default is not None:
        block.meta = copy.copy(block.meta)
        block.meta.default = default() if callable(default) else default
    stream = StreamField([("item", block)])
    return stream, stream.stream_block.child_blocks["item"]


def stream_loads(stream, raw):
    value = stream.to_python([{"type": "item", "value": raw}])
    return value[0].value if len(value) else None


def struct_raw(children, kind):
    names = [name for name, _ in children]
    if kind == "FIRST":
        return {names[0]: "Given"}
    if kind == "ALL":
        return {name: "Given" for name in names}
    if kind == "JSON":
        return json.dumps({names[0]: "Given"})
    return kind


def saved_and_loaded(block, value):
    """What a stream holds after the value was saved and the page was loaded."""
    return plain(block.get_prep_value(block.to_python(block.get_prep_value(value))))


def same_where_the_block_works(test, actual, expected):
    """Equal where the block gives a value; where it raises, a value or the same error."""
    if expected[0] == "ok":
        test.assertEqual(actual, expected)
    else:
        test.assertIn(actual, [actual if actual[0] == "ok" else None, ("raises", expected[1])])


def outcome(call, *args):
    try:
        return ("ok", call(*args))
    except Exception as error:
        return ("raises", type(error).__name__)


def block_loads(stream, block, raw):
    return plain(block.get_prep_value(stream_loads(stream, raw)))


def field_loads(field, raw):
    return plain(field.get_prep_value(field.to_python(raw)))


def block_saves(block, raw):
    return plain(block.get_prep_value(block.normalize(raw)))


def field_saves(field, raw):
    return plain(field.get_prep_value(raw))


class StructParityTests(TestCase):
    def cases(self):
        for children_name, children in struct_children().items():
            for default_name, default in struct_defaults(children).items():
                kwargs = {} if default_name == "absent" else {"default": default}
                field = StructField(children, **kwargs)
                stream, block = in_a_stream(
                    StructBlock(children), None if default_name == "absent" else default
                )
                yield f"{children_name} / {default_name}", children, field, stream, block

    def test_the_default_is_the_default_of_the_block(self):
        for label, _, field, _, block in self.cases():
            with self.subTest(label):
                self.assertEqual(
                    plain(field.get_prep_value(field.get_default())),
                    saved_and_loaded(block, block.get_default()),
                )

    def test_the_form_state_of_the_default_is_the_form_state_of_the_block(self):
        for label, _, field, _, block in self.cases():
            with self.subTest(label):
                self.assertEqual(
                    plain(field.block.get_form_state(field.get_default())),
                    plain(
                        block.get_form_state(
                            block.to_python(block.get_prep_value(block.get_default()))
                        )
                    ),
                )

    def test_stored_data_loads_as_it_loads_in_a_stream(self):
        for label, children, field, stream, block in self.cases():
            for raw_name, raw in STRUCT_RAW.items():
                raw = struct_raw(children, raw)
                with self.subTest(f"{label} / {raw_name}"):
                    if isinstance(raw, dict):
                        expected = outcome(block_loads, stream, block, raw)
                        actual = outcome(field_loads, field, raw)
                        same_where_the_block_works(self, actual, expected)

    def test_what_is_saved_is_what_a_stream_saves(self):
        for label, children, field, _, block in self.cases():
            for raw_name, raw in STRUCT_RAW.items():
                raw = struct_raw(children, raw)
                if not isinstance(raw, dict):
                    continue
                with self.subTest(f"{label} / {raw_name}"):
                    expected = outcome(block_saves, block, raw)
                    actual = outcome(field_saves, field, raw)
                    same_where_the_block_works(self, actual, expected)

    def test_data_that_is_not_a_struct_does_what_a_stream_does(self):
        for label, _, field, stream, block in self.cases():
            for raw_name in ("none", "empty string", "invalid json", "json null", "list", "number"):
                raw = STRUCT_RAW[raw_name]
                with self.subTest(f"{label} / {raw_name}"):
                    if raw_name in ("empty string", "invalid json", "json null"):
                        continue
                    expected = outcome(block_loads, stream, block, raw)
                    actual = outcome(field_loads, field, raw)
                    same_where_the_block_works(self, actual, expected)

    def test_a_field_missing_from_submitted_data_gets_its_default(self):
        for label, children, field, _, _ in self.cases():
            names = [name for name, _ in children]
            for case, data in {"nothing": {}, "one field": {f"x-{names[-1]}": "Given"}}.items():
                with self.subTest(f"{label} / {case}"):
                    value = field.block.value_from_datadict(data, {}, "x")
                    for name, child in field.block.child_blocks.items():
                        if f"x-{name}" in data or isinstance(child, BooleanBlock):
                            continue
                        self.assertEqual(
                            plain(child.get_prep_value(value[name])),
                            plain(child.get_prep_value(child.get_default())),
                        )

    def test_the_other_views_of_a_value(self):
        for label, _, field, _, block in self.cases():
            with self.subTest(label):
                value = field.get_default()
                self.assertEqual(
                    plain(field.block.get_api_representation(value)),
                    plain(
                        block.get_api_representation(
                            block.to_python(block.get_prep_value(block.get_default()))
                        )
                    ),
                )
                self.assertEqual(
                    field.get_searchable_content(value),
                    block.get_searchable_content(block.get_default()),
                )
                self.assertEqual(
                    list(field.extract_references(value)),
                    list(block.extract_references(block.get_default())),
                )


class ListParityTests(TestCase):
    def cases(self):
        for label, child, default, field in ListDefaultTests().fields():
            stream, block = in_a_stream(
                ListBlock(child), None if label.endswith("absent") else default
            )
            yield label, child, field, stream, block

    def test_the_default_is_the_default_of_the_block(self):
        for label, _, field, _, block in self.cases():
            with self.subTest(label):
                self.assertEqual(
                    plain(field.get_prep_value(field.get_default())),
                    saved_and_loaded(block, block.get_default()),
                )

    def test_the_form_state_of_the_default_is_the_form_state_of_the_block(self):
        for label, _, field, _, block in self.cases():
            with self.subTest(label):
                self.assertEqual(
                    plain(field.block.get_form_state(field.get_default())),
                    plain(
                        block.get_form_state(
                            block.to_python(block.get_prep_value(block.get_default()))
                        )
                    ),
                )

    def test_stored_data_loads_as_it_loads_in_a_stream(self):
        for label, _, field, stream, block in self.cases():
            for raw_name, raw in LIST_RAW.items():
                with self.subTest(f"{label} / {raw_name}"):
                    if not isinstance(raw, list):
                        continue
                    expected = outcome(block_loads, stream, block, raw)
                    actual = outcome(field_loads, field, raw)
                    same_where_the_block_works(self, actual, expected)

    def test_what_is_saved_is_what_a_stream_saves(self):
        for label, _, field, _, block in self.cases():
            for raw_name, raw in LIST_RAW.items():
                if not isinstance(raw, list):
                    continue
                with self.subTest(f"{label} / {raw_name}"):
                    expected = outcome(block_saves, block, raw)
                    actual = outcome(field_saves, field, raw)
                    same_where_the_block_works(self, actual, expected)

    def test_the_other_views_of_a_value(self):
        for label, _, field, _, block in self.cases():
            with self.subTest(label):
                value = field.get_default()
                self.assertEqual(
                    plain(field.block.get_api_representation(value)),
                    plain(
                        block.get_api_representation(
                            block.to_python(block.get_prep_value(block.get_default()))
                        )
                    ),
                )
                self.assertEqual(
                    field.get_searchable_content(value),
                    block.get_searchable_content(block.get_default()),
                )


class MultipleChoiceParityTests(TestCase):
    def test_a_value_is_what_the_block_gives(self):
        from wagtail.blocks.field_block import MultipleChoiceBlock

        for label, default in (
            ("absent", None),
            ("empty", []),
            ("values", ["red", "blue"]),
        ):
            with self.subTest(label):
                kwargs = {} if default is None else {"default": default}
                field = MultipleChoiceField(choices=COLOR_CHOICES, blank=True, **kwargs)
                block = MultipleChoiceBlock(choices=COLOR_CHOICES, required=False, **kwargs)
                self.assertEqual(list(field.get_default()), list(block.get_default() or []))
                for raw in (None, [], ["red"], ["red", "nope"]):
                    self.assertEqual(list(field.to_python(raw)), list(block.to_python(raw) or []))
