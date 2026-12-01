from django.db import models
from django.db.models.functions import Trim
from django.db.models.lookups import Exact
from django.db.models import Value
import uuid
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.apps import apps
from django.utils.module_loading import import_string

from utils.type_utils import isString


# Create your models here.

class SerializerAssignMixin(models.Model):

    serializer_path = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(serializer_path__isnull=True) |
                    ~Exact(Trim("serializer_path"), Value(""))
                ),
                name="%(app_label)s_%(class)s_serializer_path_not_blank"
            )
        ]

    def get_serializer(self):
        if not self.serializer_path:
            return None

        return import_string(self.serializer_path)

    def save(self, *args, **kwargs):
        if self.serializer_path is not None:
            self.serializer_path = self.serializer_path.strip() or None

        super().save(*args, **kwargs)


class BaseModel(SerializerAssignMixin, models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True

class GenericTargetQuerySet(models.QuerySet):

    def target_filter(self, model, **kwargs):

        if isString(model):
            model = apps.get_model(model)

        content_type = ContentType.objects.get_for_model(model)

        target_ids = model.objects.filter(
            **kwargs
        ).values("pk")

        return self.filter(
            content_type=content_type,
            object_id__in=target_ids
        )

class GenericTargetMixin(models.Model):
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE
    )
    object_id = models.UUIDField()

    content_object = GenericForeignKey(
        'content_type',
        'object_id'
    )

    objects = GenericTargetQuerySet.as_manager()

    class Meta:
        abstract = True

    def set_target(self, obj):
        self.content_type = ContentType.objects.get_for_model(obj)
        self.object_id = obj.pk

class NullableGenericTargetMixin(models.Model):
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        null=True,
        blank=True
    )
    object_id = models.UUIDField(null=True, blank=True)

    content_object = GenericForeignKey(
        'content_type',
        'object_id'
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(content_type__isnull=True, object_id__isnull=True) |
                    models.Q(content_type__isnull=False, object_id__isnull=False)
                ),
                name="valid_generic_relation"
            )
        ]

    def set_target(self, obj):
        """
        Assigns a target object, or clears it if obj is None.
        """
        if obj is None:
            self.content_type = None
            self.object_id = None
        else:
            self.content_type = ContentType.objects.get_for_model(obj)
            self.object_id = obj.pk


class NullableGenericTargetIntMixin(models.Model):
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        null=True,
        blank=True
    )

    # For BigAutoField / bigint PKs
    object_id = models.PositiveBigIntegerField(
        null=True,
        blank=True
    )

    content_object = GenericForeignKey(
        "content_type",
        "object_id"
    )

    class Meta:
        abstract = True

        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        content_type__isnull=True,
                        object_id__isnull=True
                    )
                    |
                    models.Q(
                        content_type__isnull=False,
                        object_id__isnull=False
                    )
                ),
                name="valid_generic_relation_int"
            )
        ]

    def set_target(self, obj):
        """
        Assigns a target object, or clears it if obj is None.
        """
        if obj is None:
            self.content_type = None
            self.object_id = None
        else:
            self.content_type = ContentType.objects.get_for_model(obj)
            self.object_id = obj.pk

class GenericPointerToClassMixin(models.Model):
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE
    )

    class Meta:
        abstract = True

    def set_model(self, model_or_instance):
        """
        Accepts either a model class or instance
        """
        self.content_type = ContentType.objects.get_for_model(
            model_or_instance,
            for_concrete_model=False
        )

    def get_model_class(self):
        return self.content_type.model_class()
    
    def __str__(self):
        model = self.content_type.model
        return f"{model}.{self.field_name} → {self.label}"
    
    
"""
    This needs to be in a separate app from BASE. Put it in an app called SCHEMA
"""
class ModelSchemaMixin:

    def get_serializer_class(self):
        raise NotImplementedError

    def get_serialized_data(self):
        serializer_class = self.get_serializer_class()
        return serializer_class(self).data

    @classmethod
    def get_schema(
        cls,
        include_choices=True,
        include_labels=True,
        choice_limit=100,
        filter_functions=None,  # dict: field_name -> callable(queryset)
    ):
        schema = {}

        for field in cls._meta.get_fields():
            if field.auto_created and not field.concrete:
                continue

            field_info = {
                "type": field.__class__.__name__,
                "required": not getattr(field, "blank", False),
                "null": getattr(field, "null", False),
                "default": getattr(field, "default", None),
            }

            if callable(field_info["default"]):
                field_info["default"] = None

            # Char/Text choices
            if include_choices and hasattr(field, "choices") and field.choices:
                field_info["choices"] = [
                    {"value": choice[0], **({"label": choice[1]} if include_labels else {})}
                    for choice in field.choices
                ]

            # ForeignKey choices
            if isinstance(field, models.ForeignKey) and include_choices:
                queryset = field.related_model.objects.all()

                limit = None
                if hasattr(field, "get_limit_choices_to"):
                    limit = field.get_limit_choices_to()
                elif hasattr(field, "_limit_choices_to"):
                    limit = field._limit_choices_to

                if limit:
                    queryset = queryset.filter(**limit)

                # Apply per-field filter if exists
                if filter_functions and field.name in filter_functions:
                    func = filter_functions[field.name]
                    if callable(func):
                        queryset = func(queryset)

                if choice_limit is not None:
                    queryset = queryset[:choice_limit]

                field_info["choices"] = [
                    {"id": obj.pk, **({"label": getattr(obj, "label", str(obj))} if include_labels else {})}
                    for obj in queryset
                ]

                field_info["related_model"] = field.related_model.__name__

            schema[field.name] = field_info

        return schema