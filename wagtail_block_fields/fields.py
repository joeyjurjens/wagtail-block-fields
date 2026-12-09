"""
StructField, ListField and MultipleChoiceField for Wagtail.

API based on how StreamField wraps StreamBlock:
https://github.com/wagtail/wagtail/blob/main/wagtail/fields.py
https://github.com/wagtail/wagtail/blob/main/wagtail/blocks/stream_block.py
"""

import copy
import copyreg
import json
from pickle import PickleError

from django.apps import apps
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.utils.functional import cached_property

from wagtail.blocks import Block, BlockField, ListBlock, StructBlock
from wagtail.blocks.definition_lookup import (
    BlockDefinitionLookup,
    BlockDefinitionLookupBuilder,
)
from wagtail.blocks.field_block import MultipleChoiceBlock
from wagtail.blocks.list_block import ListValue
from wagtail.blocks.struct_block import StructValue
from wagtail.fields import Creator


class _ListBlock(ListBlock):
    """Fixes missing form data handling for nested blocks.

    Also widens `MUTABLE_META_ATTRIBUTES`. Wagtail documents `collapsed` and the
    form options as `ListBlock` Meta options, but leaves them out of the mutable
    set - unlike `StreamBlock`, which lists `collapsed` there and so lets
    `StreamField` pass it through. Everything named here can be changed without
    a migration, which is what the mutable set is for.
    """

    MUTABLE_META_ATTRIBUTES = ListBlock.MUTABLE_META_ATTRIBUTES + [
        "collapsed",
        "form_classname",
        "form_attrs",
        "search_index",
    ]

    def value_from_datadict(self, data, files, prefix):
        if self.value_omitted_from_data(data, files, prefix):
            return self.get_default()
        return super().value_from_datadict(data, files, prefix)


class _StructBlock(StructBlock):
    """StructBlock with fixed form data handling for inline-defined blocks.

    Also declares a `MUTABLE_META_ATTRIBUTES`, which `StructBlock` leaves empty:
    without one, `set_meta_options` accepts nothing and a field has no way to
    pass the block its own Meta options.
    """

    MUTABLE_META_ATTRIBUTES = [
        "collapsed",
        "form_classname",
        "form_attrs",
        "label_format",
        "search_index",
    ]

    def get_prep_value(self, value):
        if not value:
            return {}
        return super().get_prep_value(value)

    def get_form_state(self, value):
        # a form without an instance, like the add view of a snippet, has None as
        # initial value
        return super().get_form_state(value or self.get_default())

    def value_from_datadict(self, data, files, prefix):
        return self._to_struct_value(
            [
                (
                    name,
                    (
                        block.value_from_datadict(data, files, f"{prefix}-{name}")
                        if not block.value_omitted_from_data(data, files, f"{prefix}-{name}")
                        else block.get_default()
                    ),
                )
                for name, block in self.child_blocks.items()
            ]
        )


def reduce_block_value(value):
    """Pickles a value as its field and the data it holds, as `StreamValue` does.

    The block of a value cannot be pickled when its class is generated, so the
    field it came from rebuilds it. Registered per value class, because the value
    classes of `StructBlock` subclasses are not ours to give a `__reduce__`.
    """
    field = getattr(value, "_block_field", None)
    if field is None:
        raise PickleError("A block value can only be pickled when it belongs to a block field")
    return (
        restore_block_value,
        (
            field.model._meta.app_label,
            field.model._meta.object_name,
            field.name,
            field.get_prep_value(value),
        ),
    )


def restore_block_value(app_label, model_name, field_name, prepared):
    field = apps.get_model(app_label, model_name)._meta.get_field(field_name)
    return field.to_python(prepared)


def complete_default(block, value):
    """A default with every field of every struct in it filled in.

    A default may name only some of the fields of a struct, at any depth, in a
    struct, in a list of structs, or in a struct in either. Wagtail fills in the
    outermost struct of a default and nothing below it, so what is left out of
    an inner one would be missing from the value, and reading it by name would
    fail. A value that is already a block value has all of its fields.
    """
    if (
        isinstance(block, StructBlock)
        and isinstance(value, dict)
        and not isinstance(value, StructValue)
    ):
        return block.normalize(
            {
                name: complete_default(child, value[name]) if name in value else child.get_default()
                for name, child in block.child_blocks.items()
            }
        )
    if (
        isinstance(block, ListBlock)
        and isinstance(value, (list, tuple))
        and not isinstance(value, ListValue)
    ):
        return block.normalize([complete_default(block.child_block, item) for item in value])
    return value


class BaseBlockField(models.Field):
    def __init__(self, block_lookup=None, **kwargs):
        self.block_lookup = block_lookup
        super().__init__(**kwargs)

    @cached_property
    def block(self):
        raise NotImplementedError

    def empty_value(self):
        raise NotImplementedError

    def _get_block_from_arg(self, block_arg):
        has_block_lookup = self.block_lookup is not None
        if has_block_lookup:
            lookup = BlockDefinitionLookup(self.block_lookup)

        if isinstance(block_arg, Block):
            return block_arg
        elif isinstance(block_arg, int) and has_block_lookup:
            return lookup.get_block(block_arg)
        elif isinstance(block_arg, type) and issubclass(block_arg, Block):
            return block_arg()
        return None

    @property
    def json_field(self):
        return models.JSONField(encoder=DjangoJSONEncoder)

    def get_internal_type(self):
        return "JSONField"

    def get_lookup(self, lookup_name):
        return self.json_field.get_lookup(lookup_name)

    def get_transform(self, lookup_name):
        return self.json_field.get_transform(lookup_name)

    def get_db_prep_value(self, value, connection, prepared=False):
        if not prepared:
            value = self.get_prep_value(value)
        return self.json_field.get_db_prep_value(value, connection=connection, prepared=True)

    def from_db_value(self, value, expression, connection):
        value = self.json_field.from_db_value(value, expression, connection)
        return self.to_python(value)

    def formfield(self, **kwargs):
        """A form field that starts from the complete default.

        Django hands a callable default such as `dict` to the form as it is, and
        a form for a new object has no instance to take the value from, so the
        editor would start from an empty value instead of the one a new instance
        holds. `get_default` is given as a callable instead, so each form gets a
        value of its own, and Django has no reason to render a hidden copy of the
        initial value to compare with.
        """
        defaults = {
            "form_class": BlockField,
            "block": self.block,
            "initial": self.get_default,
            "show_hidden_initial": False,
        }
        defaults.update(kwargs)
        return super().formfield(**defaults)

    def value_to_string(self, obj):
        value = self.value_from_object(obj)
        return json.dumps(self.get_prep_value(value), cls=self.json_field.encoder)

    def get_searchable_content(self, value):
        return self.block.get_searchable_content(value)

    def extract_references(self, value):
        yield from self.block.extract_references(value)

    def check(self, **kwargs):
        errors = super().check(**kwargs)
        errors.extend(self.block.check(field=self, **kwargs))
        return errors

    def contribute_to_class(self, cls, name, **kwargs):
        super().contribute_to_class(cls, name, **kwargs)
        setattr(cls, self.name, Creator(self))

    def default_value(self):
        """What the field was given as its default, or None when it has none.

        A copy, so the value a model instance holds never is the one on the
        field, and `default=None` is no default, as it is for a `StreamField`.
        """
        if not self.has_default():
            return None
        default = super().get_default()
        if isinstance(default, (StructValue, ListValue)):
            return self.block.to_python(self.block.get_prep_value(default))
        return copy.deepcopy(default)

    def own(self, value):
        value._block_field = self
        if type(value) not in copyreg.dispatch_table:
            copyreg.pickle(type(value), reduce_block_value)
        return value


class StructField(BaseBlockField):
    def __init__(self, block_type, block_lookup=None, **kwargs):
        self.block_opts = {
            name: kwargs.pop(name)
            for name in _StructBlock.MUTABLE_META_ATTRIBUTES
            if name in kwargs
        }
        self.block_type_arg = block_type
        super().__init__(block_lookup=block_lookup, **kwargs)

    @cached_property
    def block(self):
        block = self._get_block_from_arg(self.block_type_arg)

        if block is None:
            if isinstance(self.block_type_arg, list):
                has_block_lookup = self.block_lookup is not None
                if has_block_lookup:
                    lookup = BlockDefinitionLookup(self.block_lookup)

                child_blocks = []
                for name, child_block in self.block_type_arg:
                    if isinstance(child_block, int) and has_block_lookup:
                        child_blocks.append((name, lookup.get_block(child_block)))
                    else:
                        child_blocks.append((name, child_block))
                block = _StructBlock(child_blocks)
            else:
                raise TypeError(
                    f"StructField requires a StructBlock instance, class, or list of "
                    f"(name, block) tuples, got {type(self.block_type_arg).__name__}"
                )

        if not isinstance(block, StructBlock):
            raise TypeError(f"StructField requires a StructBlock, got {type(block).__name__}")

        if not isinstance(block, _StructBlock):
            block.__class__ = type(block.__class__.__name__, (_StructBlock, block.__class__), {})

        block.set_meta_options(self.block_opts)
        return block

    @property
    def struct_block(self):
        return self.block

    def empty_value(self):
        return self.block.get_default()

    def get_default(self):
        """The default as the block itself would give it, and complete.

        `StructBlock.get_default()` fills every field the default leaves out with
        that field's own default, so a struct in a `StreamField` is always
        complete. `normalize()` does not, which is why a default such as `dict`
        went through it as a struct with no fields at all.
        """
        default = self.default_value()
        if default is None:
            return self.block.get_default()
        if isinstance(default, StructValue):
            return default
        return complete_default(
            self.block,
            {
                name: default[name] if name in default else child_block.get_default()
                for name, child_block in self.block.child_blocks.items()
            },
        )

    def deconstruct(self):
        name, path, _, kwargs = super().deconstruct()
        lookup = BlockDefinitionLookupBuilder()
        block_types = [
            (child_name, lookup.add_block(child_block))
            for child_name, child_block in self.block.child_blocks.items()
        ]
        args = [block_types]
        kwargs["block_lookup"] = lookup.get_lookup_as_dict()
        return name, path, args, kwargs

    def to_python(self, value):
        if value is None:
            return self.own(self.block.get_default())
        if isinstance(value, StructValue):
            return self.own(value)
        if isinstance(value, str) and value:
            try:
                value = json.loads(value)
            except ValueError:
                return self.own(self.block.get_default())
        if isinstance(value, dict):
            return self.own(self.block.to_python(value))
        return self.own(self.block.get_default())

    def get_prep_value(self, value):
        if value is None:
            return {}
        if isinstance(value, StructValue):
            return self.block.get_prep_value(value)
        if isinstance(value, dict):
            return value
        return {}


class ListField(BaseBlockField):
    #: Meta options `ListBlock` accepts, forwarded to the block rather than
    #: handed to Django's `Field`. Without this a caller writing
    #: `ListField(Child(), collapsed=True)` gets a `TypeError` from `Field`,
    #: which says nothing about where the argument was meant to go.
    def __init__(self, child_block, block_lookup=None, **kwargs):
        self.block_opts = {
            name: kwargs.pop(name) for name in _ListBlock.MUTABLE_META_ATTRIBUTES if name in kwargs
        }
        self.child_block_arg = child_block
        super().__init__(block_lookup=block_lookup, **kwargs)

    @cached_property
    def block(self):
        child_block = self._get_block_from_arg(self.child_block_arg)

        if child_block is None:
            raise TypeError(
                f"ListField requires a Block instance or class, "
                f"got {type(self.child_block_arg).__name__}"
            )

        block = _ListBlock(child_block)
        block.set_meta_options(self.block_opts)
        return block

    @property
    def list_block(self):
        return self.block

    def empty_value(self):
        return self.block.empty_value()

    def get_default(self):
        default = self.default_value()
        if default is None:
            return self.block.get_default()
        if isinstance(default, ListValue):
            return default
        return complete_default(self.block, list(default))

    def deconstruct(self):
        name, path, _, kwargs = super().deconstruct()
        lookup = BlockDefinitionLookupBuilder()
        block_id = lookup.add_block(self.block.child_block)
        args = [block_id]
        kwargs["block_lookup"] = lookup.get_lookup_as_dict()
        return name, path, args, kwargs

    def to_python(self, value):
        if value is None:
            return self.own(self.block.empty_value())
        if isinstance(value, ListValue):
            return self.own(value)
        if isinstance(value, str) and value:
            try:
                value = json.loads(value)
            except ValueError:
                return self.own(self.block.empty_value())
        if isinstance(value, list):
            return self.own(self.block.to_python(value))
        return self.own(self.block.empty_value())

    def get_prep_value(self, value):
        if value is None:
            return []
        if isinstance(value, ListValue):
            return self.block.get_prep_value(value)
        if isinstance(value, list):
            return self.block.get_prep_value(self.block.normalize(value))
        return []


class _MultipleChoiceBlock(MultipleChoiceBlock):
    """See `_StructBlock` - a field needs somewhere to put its Meta options."""

    MUTABLE_META_ATTRIBUTES = [
        "form_classname",
        "form_attrs",
        "search_index",
    ]


class MultipleChoiceField(BaseBlockField):
    def __init__(self, choices=None, block_lookup=None, **kwargs):
        self.block_opts = {
            name: kwargs.pop(name)
            for name in _MultipleChoiceBlock.MUTABLE_META_ATTRIBUTES
            if name in kwargs
        }
        self._field_choices = choices
        super().__init__(block_lookup=block_lookup, **kwargs)

    @cached_property
    def block(self):
        if self._field_choices is None:
            raise TypeError("MultipleChoiceField requires choices to be provided")
        block = _MultipleChoiceBlock(choices=self._field_choices, required=not self.blank)
        block.set_meta_options(self.block_opts)
        return block

    def empty_value(self):
        return []

    def get_default(self):
        default = self.default_value()
        return [] if default is None else list(default)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        kwargs["choices"] = self._field_choices
        return name, path, args, kwargs

    def to_python(self, value):
        if value is None:
            return []
        if isinstance(value, str) and value:
            try:
                value = json.loads(value)
            except ValueError:
                return []
        if isinstance(value, list):
            return self.block.normalize(value)
        return []

    def get_prep_value(self, value):
        if value is None:
            return []
        if isinstance(value, list):
            return list(value)
        return []
