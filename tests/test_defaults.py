import copy
import json
import re

from django.core.serializers.json import DjangoJSONEncoder
from django.db.migrations.writer import MigrationWriter
from django.forms import modelform_factory
from django.test import TestCase

from wagtail.blocks import (
    BooleanBlock,
    CharBlock,
    ChoiceBlock,
    DateBlock,
    IntegerBlock,
    ListBlock,
    RichTextBlock,
    StreamBlock,
    StructBlock,
)
from wagtail.blocks.field_block import MultipleChoiceBlock
from wagtail.blocks.list_block import ListValue
from wagtail.blocks.struct_block import StructValue
from wagtail.images.blocks import ImageChooserBlock
from wagtail_block_fields import ListField, MultipleChoiceField, StructField

from .testapp.models import (
    COLOR_CHOICES,
    AddressBlock,
    DefaultedBlock,
    DefaultsTestModel,
)


def plain(value):
    """A value as JSON, without the ids a list or stream gives its items."""
    data = json.loads(json.dumps(value, cls=DjangoJSONEncoder))

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k not in ("id", "key")}
        if isinstance(node, list):
            return [strip(v) for v in node]
        if isinstance(node, str):
            return re.sub(r'"key": "[a-z0-9]+"', '"key": ""', node)
        return node

    return strip(data)


def reference(block, default):
    """The block as it would sit in a StreamField, with that default."""
    block = copy.copy(block)
    block.meta = copy.copy(block.meta)
    block.meta.default = default() if callable(default) else default
    return block


def called(value):
    return lambda: copy.deepcopy(value)


def assert_complete(test, block, value, path="value"):
    """Every struct, at any depth, holds a value for each of its fields."""
    if isinstance(block, StructBlock):
        test.assertIsInstance(value, StructValue, path)
        test.assertEqual(list(value), list(block.child_blocks), path)
        for name, child in block.child_blocks.items():
            assert_complete(test, child, value[name], f"{path}.{name}")
    elif isinstance(block, ListBlock):
        test.assertIsInstance(value, ListValue, path)
        for index, item in enumerate(value):
            assert_complete(test, block.child_block, item, f"{path}[{index}]")


def struct_children():
    return {
        "all_defaults": [
            ("title", CharBlock(default="Title")),
            ("count", IntegerBlock(default=42)),
            ("flag", BooleanBlock(default=True, required=False)),
        ],
        "no_defaults": [
            ("title", CharBlock()),
            ("count", IntegerBlock(required=False)),
            ("body", RichTextBlock(required=False)),
            ("date", DateBlock(required=False)),
            ("image", ImageChooserBlock(required=False)),
            ("colors", MultipleChoiceBlock(choices=COLOR_CHOICES, required=False)),
            ("kind", ChoiceBlock(choices=[("a", "A"), ("b", "B")], default="b")),
        ],
        "mixed": [
            ("title", CharBlock()),
            ("count", IntegerBlock(default=42)),
            ("note", CharBlock(required=False, default="Note")),
        ],
        "nested": [
            ("title", CharBlock(default="Title")),
            (
                "inner",
                StructBlock([("a", CharBlock(default="A")), ("b", CharBlock())]),
            ),
            ("items", ListBlock(CharBlock(default="x"))),
            ("people", ListBlock(AddressBlock())),
            ("stream", StreamBlock([("p", CharBlock())])),
        ],
    }


def struct_defaults(children):
    first = children[0][0]
    return {
        "absent": None,
        "empty dict": dict,
        "empty literal": {},
        "first field": {first: "Chosen"},
        "unknown key": {"nope": "ignored"},
        "unknown key and a field": {"nope": 1, first: "Chosen"},
        "callable partial": called({first: "Called"}),
        "callable empty": called({}),
    }


class StructDefaultTests(TestCase):
    def fields(self):
        for children_name, children in struct_children().items():
            for default_name, default in struct_defaults(children).items():
                kwargs = {} if default_name == "absent" else {"default": default}
                yield (
                    f"{children_name} / {default_name}",
                    children,
                    default,
                    StructField(children, **kwargs),
                )

    def test_a_default_is_what_the_block_gives_in_a_stream(self):
        for label, children, default, field in self.fields():
            with self.subTest(label):
                block = StructBlock(children)
                expected = reference(block, {} if default is None else default)
                self.assertEqual(
                    plain(field.block.get_prep_value(field.get_default())),
                    plain(expected.get_prep_value(expected.get_default())),
                )
                self.assertEqual(list(field.get_default()), list(expected.get_default()))

    def test_a_default_is_complete(self):
        for label, _, _, field in self.fields():
            with self.subTest(label):
                assert_complete(self, field.block, field.get_default())

    def test_a_default_is_what_a_stored_value_loads_as(self):
        for label, _, _, field in self.fields():
            with self.subTest(label):
                prepared = field.get_prep_value(field.get_default())
                loaded = field.to_python(json.loads(json.dumps(prepared, cls=DjangoJSONEncoder)))
                self.assertEqual(
                    plain(field.get_prep_value(loaded)),
                    plain(prepared),
                )

    def test_an_empty_stored_value_is_the_default_of_a_field_with_no_default(self):
        for name, children in struct_children().items():
            with self.subTest(name):
                field = StructField(children)
                self.assertEqual(
                    plain(field.get_prep_value(field.to_python({}))),
                    plain(field.get_prep_value(field.get_default())),
                )

    def test_a_default_is_its_own_value_each_time(self):
        for label, _, default, field in self.fields():
            with self.subTest(label):
                first, second = field.get_default(), field.get_default()
                self.assertIsNot(first, second)
                for child in first.values():
                    if isinstance(child, ListValue):
                        child.append("changed")
                    elif isinstance(child, StructValue):
                        child["changed"] = True
                self.assertEqual(
                    plain(field.get_prep_value(second)),
                    plain(field.get_prep_value(field.get_default())),
                )
                if isinstance(default, dict):
                    self.assertEqual(plain(default), plain(copy.deepcopy(default)))

    def test_the_default_dict_is_left_alone(self):
        default = {"title": "Chosen", "inner": {"a": "Given"}}
        before = copy.deepcopy(default)
        field = StructField(struct_children()["nested"], default=default)
        field.get_default()["title"] = "changed"
        field.get_default()
        self.assertEqual(default, before)

    def test_a_callable_default_is_called_for_each_default(self):
        calls = []

        def make():
            calls.append(1)
            return {"title": "Called"}

        field = StructField(struct_children()["mixed"], default=make)
        field.get_default()
        field.get_default()
        self.assertEqual(len(calls), 2)

    def test_a_struct_value_as_default_is_used_as_it_is(self):
        block = StructBlock(struct_children()["mixed"])
        value = block.normalize({"title": "Given", "count": 7, "note": "n"})
        field = StructField(struct_children()["mixed"], default=value)
        default = field.get_default()
        self.assertEqual(dict(default), {"title": "Given", "count": 7, "note": "n"})

    def test_none_as_default_is_no_default(self):
        for name, children in struct_children().items():
            with self.subTest(name):
                field = StructField(children, null=True, blank=True, default=None)
                expected = StructField(children)
                self.assertEqual(
                    plain(field.get_prep_value(field.get_default())),
                    plain(expected.get_prep_value(expected.get_default())),
                )

    def test_a_block_that_has_a_default_of_its_own(self):
        field = StructField(DefaultedBlock())
        self.assertEqual(
            dict(field.get_default()),
            {"title": "From Meta", "subtitle": "Subtitle"},
        )
        field = StructField(DefaultedBlock(), default={"subtitle": "Own"})
        self.assertEqual(dict(field.get_default()), {"title": None, "subtitle": "Own"})
        field = StructField(DefaultedBlock(), default=dict)
        self.assertEqual(
            plain(field.get_prep_value(field.get_default())),
            plain(field.block.get_prep_value(reference(DefaultedBlock(), {}).get_default())),
        )

    def test_a_nested_partial_default_is_complete(self):
        field = StructField(
            struct_children()["nested"],
            default={
                "inner": {"a": "Given"},
                "people": [{"street": "Main"}],
            },
        )
        default = field.get_default()
        assert_complete(self, field.block, default)
        self.assertEqual(default["inner"]["a"], "Given")
        self.assertIsNone(default["inner"]["b"])
        self.assertEqual(default["people"][0]["street"], "Main")
        self.assertIsNone(default["people"][0]["city"])

    def test_the_value_of_a_new_instance_is_complete(self):
        instance = DefaultsTestModel()
        for name in ("struct_empty", "struct_partial", "struct_callable", "struct_nested"):
            with self.subTest(name):
                field = DefaultsTestModel._meta.get_field(name)
                assert_complete(self, field.block, getattr(instance, name))

    def test_two_new_instances_do_not_share_a_value(self):
        first, second = DefaultsTestModel(), DefaultsTestModel()
        first.struct_nested["items"].append("changed")
        first.struct_empty["street"] = "changed"
        self.assertEqual(list(second.struct_nested["items"]), ["x"])
        self.assertIsNone(second.struct_empty["street"])


class StructAssignmentTests(TestCase):
    def test_what_a_field_is_given_is_what_it_saves(self):
        field = StructField(struct_children()["mixed"])
        for label, given in {
            "none": None,
            "empty dict": {},
            "partial dict": {"title": "Given"},
            "full dict": {"title": "Given", "count": 1, "note": "n"},
            "struct value": field.block.normalize({"title": "S", "count": 2, "note": "s"}),
            "other type": 12,
        }.items():
            with self.subTest(label):
                prepared = field.get_prep_value(given)
                json.dumps(prepared, cls=DjangoJSONEncoder)
                loaded = field.to_python(prepared)
                assert_complete(self, field.block, loaded)

    def test_to_python_of_anything_is_complete(self):
        field = StructField(struct_children()["nested"])
        for label, stored in {
            "none": None,
            "empty": {},
            "partial": {"title": "Given"},
            "unknown key": {"nope": 1},
            "inner partial": {"inner": {"a": "Given"}},
            "json string": '{"title": "Given"}',
            "empty string": "",
            "invalid json": "{nope",
            "json null": "null",
            "json list": "[1, 2]",
            "list": [1, 2],
            "number": 12,
            "boolean": True,
        }.items():
            with self.subTest(label):
                assert_complete(self, field.block, field.to_python(stored))

    def test_to_python_is_what_the_block_gives_for_the_same_data(self):
        field = StructField(struct_children()["mixed"])
        for stored in ({}, {"title": "Given"}, {"title": "Given", "count": 3, "note": "n"}):
            with self.subTest(stored):
                self.assertEqual(
                    plain(field.get_prep_value(field.to_python(stored))),
                    plain(field.block.get_prep_value(field.block.to_python(stored))),
                )

    def test_a_value_without_a_field_is_the_default_when_saved(self):
        field = StructField(struct_children()["mixed"])
        self.assertEqual(plain(field.get_prep_value(None)), {})
        self.assertEqual(
            plain(field.get_prep_value(field.to_python(field.get_prep_value(None)))),
            plain(field.get_prep_value(field.get_default())),
        )


class ListDefaultTests(TestCase):
    def children(self):
        return {
            "default": CharBlock(default="x"),
            "no default": CharBlock(),
            "integer": IntegerBlock(default=3),
            "struct": AddressBlock(),
            "list": ListBlock(CharBlock(default="y")),
            "chooser": ImageChooserBlock(required=False),
        }

    def defaults(self, name):
        shared = {
            "absent": None,
            "empty list": list,
            "empty literal": [],
            "callable empty": called([]),
        }
        by_child = {
            "default": {"values": ["a", "b"], "callable": called(["a"])},
            "no default": {"values": ["a"], "callable": called(["a", "b"])},
            "integer": {"values": [1, 2], "callable": called([5])},
            "struct": {
                "values": [{"street": "Main", "city": "Town"}],
                "partial": [{"street": "Main"}],
                "empty item": [{}],
                "callable partial": called([{"street": "Main"}]),
            },
            "list": {"values": [["a"], ["b", "c"]], "empty inner": [[]]},
            "chooser": {"values": [None]},
        }[name]
        return {**shared, **by_child}

    def fields(self):
        for name, child in self.children().items():
            for default_name, default in self.defaults(name).items():
                kwargs = {} if default_name == "absent" else {"default": default}
                yield f"{name} / {default_name}", child, default, ListField(child, **kwargs)

    def test_a_default_is_what_the_block_gives_in_a_stream(self):
        for label, child, default, field in self.fields():
            if isinstance(child, StructBlock):
                continue
            with self.subTest(label):
                block = ListBlock(child)
                expected = block if default is None else reference(block, default)
                self.assertEqual(
                    plain(field.block.get_prep_value(field.get_default())),
                    plain(expected.get_prep_value(expected.get_default())),
                )

    def test_a_default_is_complete(self):
        for label, _, _, field in self.fields():
            with self.subTest(label):
                assert_complete(self, field.block, field.get_default())

    def test_a_default_is_what_a_stored_value_loads_as(self):
        for label, _, _, field in self.fields():
            with self.subTest(label):
                prepared = field.get_prep_value(field.get_default())
                loaded = field.to_python(json.loads(json.dumps(prepared, cls=DjangoJSONEncoder)))
                self.assertEqual(plain(field.get_prep_value(loaded)), plain(prepared))

    def test_a_default_is_its_own_value_each_time(self):
        for label, _, _, field in self.fields():
            with self.subTest(label):
                first, second = field.get_default(), field.get_default()
                self.assertIsNot(first, second)
                before = plain(field.get_prep_value(second))
                first.append(first[0] if len(first) else "changed")
                self.assertEqual(plain(field.get_prep_value(second)), before)

    def test_the_default_list_is_left_alone(self):
        default = ["a", "b"]
        field = ListField(CharBlock(), default=default)
        field.get_default().append("c")
        field.get_default()
        self.assertEqual(default, ["a", "b"])

    def test_a_list_value_and_a_tuple_as_default(self):
        block = ListBlock(CharBlock())
        field = ListField(CharBlock(), default=block.normalize(["a", "b"]))
        self.assertEqual(list(field.get_default()), ["a", "b"])
        field = ListField(CharBlock(), default=("a", "b"))
        self.assertEqual(list(field.get_default()), ["a", "b"])

    def test_none_as_default_is_no_default(self):
        for name, child in self.children().items():
            with self.subTest(name):
                field = ListField(child, null=True, blank=True, default=None)
                expected = ListField(child)
                self.assertEqual(
                    plain(field.get_prep_value(field.get_default())),
                    plain(expected.get_prep_value(expected.get_default())),
                )

    def test_what_a_default_names_in_a_struct_is_kept(self):
        for label, child, default, field in self.fields():
            if not isinstance(child, StructBlock) or default is None or default in (list, []):
                continue
            with self.subTest(label):
                given = default() if callable(default) else default
                value = field.get_default()
                self.assertEqual(len(value), len(given))
                for item, wanted in zip(value, given):
                    for name, wanted_value in wanted.items():
                        self.assertEqual(item[name], wanted_value)

    def test_a_partial_struct_in_a_default_is_complete(self):
        field = ListField(AddressBlock(), default=[{"street": "Main"}, {}])
        default = field.get_default()
        assert_complete(self, field.block, default)
        self.assertEqual(default[0]["street"], "Main")
        self.assertIsNone(default[0]["city"])

    def test_to_python_of_anything_is_complete(self):
        field = ListField(AddressBlock())
        for label, stored in {
            "none": None,
            "empty": [],
            "partial item": [{"street": "Main"}],
            "empty item": [{}],
            "json string": '[{"street": "Main"}]',
            "empty string": "",
            "invalid json": "[nope",
            "json null": "null",
            "dict": {"a": 1},
            "number": 12,
        }.items():
            with self.subTest(label):
                value = field.to_python(stored)
                self.assertIsInstance(value, ListValue)
                assert_complete(self, field.block, value)

    def test_what_a_field_is_given_is_what_it_saves(self):
        field = ListField(AddressBlock())
        for label, given in {
            "none": None,
            "empty": [],
            "partial item": [{"street": "Main"}],
            "list value": field.block.normalize([{"street": "Main", "city": "Town"}]),
            "other type": 12,
        }.items():
            with self.subTest(label):
                prepared = field.get_prep_value(given)
                json.dumps(prepared, cls=DjangoJSONEncoder)
                assert_complete(self, field.block, field.to_python(prepared))

    def test_the_value_of_a_new_instance_is_complete(self):
        instance = DefaultsTestModel()
        for name in ("list_default", "list_empty", "list_absent", "list_none", "list_structs"):
            with self.subTest(name):
                field = DefaultsTestModel._meta.get_field(name)
                assert_complete(self, field.block, getattr(instance, name))

    def test_two_new_instances_do_not_share_a_value(self):
        first, second = DefaultsTestModel(), DefaultsTestModel()
        first.list_default.append("changed")
        first.list_structs[0]["street"] = "changed"
        self.assertEqual(list(second.list_default), ["a", "b"])
        self.assertEqual(second.list_structs[0]["street"], "Main")


class MultipleChoiceDefaultTests(TestCase):
    def test_a_default(self):
        for label, kwargs, expected in (
            ("absent", {}, []),
            ("none", {"default": None}, []),
            ("empty list", {"default": list}, []),
            ("empty literal", {"default": []}, []),
            ("list", {"default": ["red", "blue"]}, ["red", "blue"]),
            ("callable", {"default": called(["green"])}, ["green"]),
            ("tuple", {"default": ("red",)}, ["red"]),
        ):
            with self.subTest(label):
                field = MultipleChoiceField(choices=COLOR_CHOICES, **kwargs)
                self.assertEqual(list(field.get_default()), expected)
                self.assertIsInstance(field.get_default(), list)

    def test_a_default_is_its_own_value_each_time(self):
        for default in (["red"], called(["red"]), list):
            with self.subTest(default):
                field = MultipleChoiceField(choices=COLOR_CHOICES, default=default)
                first, second = field.get_default(), field.get_default()
                self.assertIsNot(first, second)
                first.append("changed")
                self.assertNotIn("changed", field.get_default())

    def test_the_default_list_is_left_alone(self):
        default = ["red"]
        field = MultipleChoiceField(choices=COLOR_CHOICES, default=default)
        field.get_default().append("blue")
        self.assertEqual(default, ["red"])

    def test_two_new_instances_do_not_share_a_value(self):
        first, second = DefaultsTestModel(), DefaultsTestModel()
        first.choices_default.append("blue")
        first.choices_empty.append("blue")
        self.assertEqual(second.choices_default, ["red"])
        self.assertEqual(second.choices_empty, [])

    def test_to_python_of_anything_is_a_list(self):
        field = MultipleChoiceField(choices=COLOR_CHOICES)
        for stored in (None, [], ["red"], '["red"]', "", "[nope", "null", {"a": 1}, 12):
            with self.subTest(stored):
                self.assertIsInstance(field.to_python(stored), list)


class DefaultInTheDatabaseTests(TestCase):
    def test_a_row_made_without_values_loads_as_it_was_made(self):
        made = DefaultsTestModel.objects.create()
        loaded = DefaultsTestModel.objects.get(pk=made.pk)
        for field in DefaultsTestModel._meta.get_fields():
            if not isinstance(field, (StructField, ListField, MultipleChoiceField)):
                continue
            with self.subTest(field.name):
                self.assertEqual(
                    plain(field.get_prep_value(getattr(loaded, field.name))),
                    plain(field.get_prep_value(getattr(made, field.name))),
                )

    def test_a_loaded_row_is_complete(self):
        made = DefaultsTestModel.objects.create()
        loaded = DefaultsTestModel.objects.get(pk=made.pk)
        for field in DefaultsTestModel._meta.get_fields():
            if isinstance(field, (StructField, ListField)):
                with self.subTest(field.name):
                    assert_complete(self, field.block, getattr(loaded, field.name))

    def test_a_row_that_stores_only_what_the_default_names_loads_complete(self):
        made = DefaultsTestModel.objects.create()
        DefaultsTestModel.objects.filter(pk=made.pk).update(struct_partial={"title": "Chosen"})
        loaded = DefaultsTestModel.objects.get(pk=made.pk)
        self.assertEqual(loaded.struct_partial["count"], 42)

    def test_refresh_from_db(self):
        made = DefaultsTestModel.objects.create()
        made.refresh_from_db()
        assert_complete(self, made._meta.get_field("struct_nested").block, made.struct_nested)

    def test_bulk_create(self):
        DefaultsTestModel.objects.bulk_create([DefaultsTestModel(), DefaultsTestModel()])
        for row in DefaultsTestModel.objects.all():
            self.assertEqual(row.struct_partial["title"], "Chosen")
            self.assertEqual(list(row.list_default), ["a", "b"])
            self.assertEqual(row.choices_default, ["red"])

    def test_full_clean_of_a_new_instance(self):
        instance = DefaultsTestModel()
        instance.full_clean()

    def test_an_instance_can_be_copied_and_pickled(self):
        import pickle

        made = DefaultsTestModel.objects.create()
        again = pickle.loads(pickle.dumps(made))
        field = made._meta.get_field("struct_nested")
        self.assertEqual(
            plain(field.get_prep_value(again.struct_nested)),
            plain(field.get_prep_value(made.struct_nested)),
        )
        copy.deepcopy(made)

    def test_the_default_of_a_nullable_field(self):
        made = DefaultsTestModel.objects.create()
        loaded = DefaultsTestModel.objects.get(pk=made.pk)
        assert_complete(self, loaded._meta.get_field("struct_none").block, loaded.struct_none)
        assert_complete(self, loaded._meta.get_field("list_none").block, loaded.list_none)
        self.assertEqual(loaded.choices_none, [])


class DefaultInTheFormTests(TestCase):
    def form_class(self):
        return modelform_factory(DefaultsTestModel, fields="__all__")

    def test_the_initial_value_of_each_field_is_its_default(self):
        form = self.form_class()()
        for name, form_field in form.fields.items():
            model_field = DefaultsTestModel._meta.get_field(name)
            with self.subTest(name):
                self.assertEqual(
                    plain(model_field.get_prep_value(form.get_initial_for_field(form_field, name))),
                    plain(model_field.get_prep_value(model_field.get_default())),
                )

    def test_the_form_renders(self):
        html = self.form_class()().as_p()
        self.assertIn("Chosen", html)

    def test_the_form_state_of_a_default_is_complete(self):
        for name in (
            "struct_empty",
            "struct_partial",
            "struct_nested",
            "struct_absent",
            "struct_none",
        ):
            with self.subTest(name):
                field = DefaultsTestModel._meta.get_field(name)
                state = field.block.get_form_state(field.get_default())
                self.assertEqual(list(state), list(field.block.child_blocks))
                json.dumps(state, cls=DjangoJSONEncoder)

    def test_a_form_without_an_instance_or_value_renders(self):
        for name in (
            "struct_empty",
            "struct_nested",
            "list_default",
            "list_structs",
            "choices_default",
        ):
            with self.subTest(name):
                form_field = DefaultsTestModel._meta.get_field(name).formfield()
                for value in (None, form_field.initial):
                    form_field.widget.render(name, value() if callable(value) else value)


class DefaultInMigrationsTests(TestCase):
    def test_each_field_can_be_written_to_a_migration(self):
        for field in DefaultsTestModel._meta.get_fields():
            if not isinstance(field, (StructField, ListField, MultipleChoiceField)):
                continue
            with self.subTest(field.name):
                string, imports = MigrationWriter.serialize(field)
                self.assertIn("wagtail_block_fields", string)

    def test_a_field_deconstructs_to_the_same_default(self):
        for field in DefaultsTestModel._meta.get_fields():
            if not isinstance(field, (StructField, ListField, MultipleChoiceField)):
                continue
            if field.name == "struct_absent":
                continue
            with self.subTest(field.name):
                name, path, args, kwargs = field.deconstruct()
                rebuilt = field.__class__(*args, **kwargs)
                self.assertEqual(field.has_default(), rebuilt.has_default())
                self.assertEqual(
                    plain(field.get_prep_value(field.get_default())),
                    plain(rebuilt.get_prep_value(rebuilt.get_default())),
                )
                self.assertEqual(
                    plain(field.clone().get_prep_value(field.clone().get_default())),
                    plain(field.get_prep_value(field.get_default())),
                )

    def test_a_migration_keeps_the_children_of_a_block_and_not_its_own_meta(self):
        field = DefaultsTestModel._meta.get_field("struct_absent")
        _, _, args, kwargs = field.deconstruct()
        rebuilt = StructField(*args, **kwargs)
        self.assertEqual(list(rebuilt.block.child_blocks), list(field.block.child_blocks))
        self.assertEqual(rebuilt.get_default()["subtitle"], "Subtitle")
