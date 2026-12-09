from django.db import models

from wagtail.blocks import (
    CharBlock,
    IntegerBlock,
    ListBlock,
    RichTextBlock,
    StreamBlock,
    StructBlock,
)
from wagtail.blocks.field_block import MultipleChoiceBlock, PageChooserBlock
from wagtail.documents.blocks import DocumentChooserBlock
from wagtail.images.blocks import ImageChooserBlock
from wagtail_block_fields import ListField, MultipleChoiceField, StructField

COLOR_CHOICES = [
    ("red", "Red"),
    ("green", "Green"),
    ("blue", "Blue"),
]


class AddressBlock(StructBlock):
    street = CharBlock()
    city = CharBlock()
    postal_code = CharBlock(required=False)


class TestModel(models.Model):
    name = models.CharField(max_length=255)
    address = StructField(AddressBlock(), null=True, blank=True)
    contact = StructField(
        [
            ("email", CharBlock()),
            ("phone", CharBlock(required=False)),
        ],
        null=True,
        blank=True,
    )
    tags = ListField(CharBlock(), null=True, blank=True)
    addresses = ListField(AddressBlock(), null=True, blank=True)

    class Meta:
        app_label = "testapp"


class ChooserTestModel(models.Model):
    name = models.CharField(max_length=255)
    hero = StructField(
        [
            ("title", CharBlock()),
            ("description", RichTextBlock(required=False)),
            ("image", ImageChooserBlock(required=False)),
        ],
        null=True,
        blank=True,
    )
    gallery = ListField(ImageChooserBlock(), null=True, blank=True)
    attachments = ListField(DocumentChooserBlock(), null=True, blank=True)
    related_pages = ListField(PageChooserBlock(), null=True, blank=True)

    class Meta:
        app_label = "testapp"


class NestedTestModel(models.Model):
    name = models.CharField(max_length=255)
    nested_addresses = StructField(
        [
            ("primary", AddressBlock()),
            ("secondary", AddressBlock(required=False)),
        ],
        null=True,
        blank=True,
    )
    address_groups = ListField(ListBlock(AddressBlock()), null=True, blank=True)

    class Meta:
        app_label = "testapp"


class StreamBlockTestModel(models.Model):
    name = models.CharField(max_length=255)
    section = StructField(
        [
            ("heading", CharBlock()),
            (
                "content",
                StreamBlock(
                    [
                        ("paragraph", RichTextBlock()),
                        ("image", ImageChooserBlock()),
                    ]
                ),
            ),
        ],
        null=True,
        blank=True,
    )

    class Meta:
        app_label = "testapp"


class MultipleChoiceTestModel(models.Model):
    name = models.CharField(max_length=255)
    colors = MultipleChoiceField(choices=COLOR_CHOICES, null=True, blank=True)
    info = StructField(
        [
            ("label", CharBlock()),
            ("tags", MultipleChoiceBlock(choices=COLOR_CHOICES)),
        ],
        null=True,
        blank=True,
    )

    class Meta:
        app_label = "testapp"


def partial_title():
    return {"title": "Called"}


class DefaultedBlock(StructBlock):
    title = CharBlock()
    subtitle = CharBlock(default="Subtitle")

    class Meta:
        default = {"title": "From Meta"}


class DefaultsTestModel(models.Model):
    struct_empty = StructField(AddressBlock(), default=dict)
    struct_partial = StructField(
        [("title", CharBlock()), ("count", IntegerBlock(default=42))],
        default={"title": "Chosen"},
    )
    struct_callable = StructField(
        [("title", CharBlock()), ("count", IntegerBlock(default=42))],
        default=partial_title,
    )
    struct_none = StructField(AddressBlock(), null=True, blank=True, default=None)
    struct_absent = StructField(DefaultedBlock(), blank=True)
    struct_nested = StructField(
        [
            ("inner", StructBlock([("a", CharBlock(default="A")), ("b", CharBlock())])),
            ("items", ListBlock(CharBlock(default="x"))),
        ],
        default=dict,
    )
    list_default = ListField(CharBlock(), default=["a", "b"])
    list_empty = ListField(AddressBlock(), default=list)
    list_absent = ListField(CharBlock(default="x"))
    list_none = ListField(CharBlock(), null=True, blank=True, default=None)
    list_structs = ListField(AddressBlock(), default=[{"street": "Main"}])
    choices_empty = MultipleChoiceField(choices=COLOR_CHOICES, blank=True, default=list)
    choices_default = MultipleChoiceField(choices=COLOR_CHOICES, default=["red"])
    choices_none = MultipleChoiceField(choices=COLOR_CHOICES, null=True, blank=True, default=None)

    class Meta:
        app_label = "testapp"
