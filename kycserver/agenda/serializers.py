from rest_framework import serializers
from django.utils import timezone
from .models import AgendaEventType, AgendaEvent
from users.models import User


class AgendaEventTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = AgendaEventType
        fields = ["id", "name", "description"]
        read_only_fields = ["id"]


class AgendaEventSerializer(serializers.ModelSerializer):
    # Nested event type
    event_type = AgendaEventTypeSerializer(read_only=True)
    event_type_id = serializers.PrimaryKeyRelatedField(
        queryset=AgendaEventType.objects.all(),
        source="event_type",
        write_only=True,
        required=False,
        allow_null=True
    )

    # Organizer
    organizer = serializers.StringRelatedField(read_only=True)
    organizer_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source="organizer",
        write_only=True,
        required=False,
        allow_null=True
    )

    content_type = serializers.PrimaryKeyRelatedField(read_only=True)

    object_id = serializers.UUIDField(read_only=True)

    content_object = serializers.StringRelatedField(read_only=True)

    # Computed fields
    is_past = serializers.ReadOnlyField()
    is_active = serializers.ReadOnlyField()

    status_label = serializers.CharField(
        source="get_status_display",
        read_only=True
    )

    def validate(self, data):
        for field in ["start_time", "end_time"]:
            value = data.get(field)
            if value and timezone.is_naive(value):
                data[field] = timezone.make_aware(value)
        return data

    class Meta:
        model = AgendaEvent
        fields = [
            "id",
            "title",
            "description",
            "event_type",
            "event_type_id",
            "start_time",
            "end_time",
            "all_day",
            "location",
            "organizer",
            "organizer_id",
            "status",
            "status_label",
            "is_past",
            "is_active",
            "created_at",
            "updated_at",
            "content_type",
            "object_id",
            "content_object"
        ]
        read_only_fields = ["id", "is_past", "is_active"]
