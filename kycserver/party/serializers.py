from django.apps import apps

from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from django.db import transaction

from .models import PartyRelationshipCode, PartyRelationshipMetadata, PartyRelationshipMetadataCode, PartyType, Party, PartyRelationship

import logging
logger = logging.getLogger()

# --- PartyType ---
class PartyTypeSerializer(serializers.ModelSerializer):
    model_fields = serializers.SerializerMethodField()

    class Meta:
        model = PartyType
        fields = [
            "id",
            "code",
            "name",
            "description",
            "is_active",
            "created_at",
            "model_fields"
        ]
        read_only_fields = ["id", "created_at"]

    def get_model_fields(self, obj):
        return obj.get_model_fields()


# --- Party ---
class PartySerializer(serializers.ModelSerializer):
    party_type = serializers.SlugRelatedField(
        slug_field="code",
        read_only=True
    )

    entity_type = serializers.SerializerMethodField()

    entity = serializers.SerializerMethodField() 

    class Meta:
        model = Party
        fields = [
            "id",
            "party_type",
            "name",
            "is_active",
            "entity_type",
            "created_at",
            "entity",
            "updated_at",
        ]

    def get_entity_type(self, obj):
        return obj.content_type.model
    
    def get_entity(self, obj):
        target = obj.content_object
        if not target:
            return None

        if hasattr(target, "get_serialized_data"):
            return target.get_serialized_data()

        return {
            "id": str(target.pk),
            "repr": str(target),
        }

# --- PartyRelationship ---



class PartyRelationshipReadSerializer(serializers.ModelSerializer):

    party = PartySerializer()
    target_party = PartySerializer()
    role = serializers.SerializerMethodField()

    class Meta:
            model = PartyRelationship
            fields = [
                "id",
                "party",
                "target_party",
                "role",
                "start_date",
                "end_date",
                "created_at",
                "updated_at",
                'contact'
            ]
            read_only_fields = ["id", "created_at", "updated_at"]

    def get_role(self, obj):
        from kyc.serializers import RelationshipRoleSerializer
        return RelationshipRoleSerializer(obj.role).data

class PartyRelationshipUpdateSerializer(serializers.ModelSerializer):
    end_date = serializers.DateField(required=False, allow_null=True)
    contact = serializers.BooleanField(required=False)

    class Meta:
        model = PartyRelationship
        fields = ["end_date", "contact"]

    def validate(self, data):
        instance = self.instance

        # Handle end_date rules
        if "end_date" in data:
            # Prevent modifying once already set
            if instance.end_date is not None:
                raise ValidationError({
                    "end_date": "Cannot modify end_date once it is set."
                })

            # Prevent explicitly setting null (optional rule)
            if data["end_date"] is None:
                raise ValidationError({
                    "end_date": "Cannot be null once set."
                })

        return data

class PartyCreateSerializer(serializers.ModelSerializer):
    # Use SlugRelatedField to map 'party_type' from its code
    party_type = serializers.SlugRelatedField(
        slug_field="code",
        queryset=PartyType.objects.all()  # avoid filtered queryset for reliability
    )

    # Nested entity data, write_only so it doesn't appear in output
    data = serializers.JSONField(write_only=True)

    class Meta:
        model = Party
        fields = ["party_type", "name", "data"]

    def validate_party_type(self, value):
        # Ensure the party_type is active
        if not value.is_active:
            raise serializers.ValidationError("PartyType is not active")
        return value

    def create(self, validated_data):
        # Pop entity-specific data
        entity_data = validated_data.pop("data")
        party_type = validated_data["party_type"]

        #logger.error("This is the validated data")
        #for k, v in validated_data.items():
        #    logger.error(f"{k} -> {v}")

        # Dynamically create the underlying entity
        entity = party_type.create_entity(entity_data)

        # Create the Party instance
        party = Party.objects.create(
            content_object=entity,
            **validated_data
        )
        return party

class PartyInputField(serializers.Field):
    def to_internal_value(self, data):
        '''
        Accepts:
        {
            "type": "new",
            "party_type": "...",
            "name": "...",
            "data": {...}
        }

        OR

        {
            "type": "existing",
            "id": "uuid"
        }
        '''
        input_type = data.get("type")

        if input_type == "existing":
            party_id = data.get("id")
            if not party_id:
                raise serializers.ValidationError("ID is required for existing party")

            try:
                return Party.objects.get(pk=party_id)
            except Party.DoesNotExist:
                raise serializers.ValidationError("Party not found")

        elif input_type == "new":
            payload = data.get("data", data)

            serializer = PartyCreateSerializer(data=payload)
            try:
                serializer.is_valid(raise_exception=True)
            except serializers.ValidationError as exc:
                errors = exc.detail

                if "name" in errors:
                    name = payload.get("name")
                    errors["name"] = [
                        f"Party '{name}' already exists."
                    ]

                raise serializers.ValidationError(errors)
            return serializer.save()

        else:
            raise serializers.ValidationError("Invalid type. Must be 'new' or 'existing'")

    def to_representation(self, value):
        # You can customize this later if needed
        return str(value.pk)
    
class PartyRelationshipSerializer(serializers.ModelSerializer):

    party = PartyInputField()
    target_party = PartyInputField()

    '''target_party = serializers.PrimaryKeyRelatedField(
        queryset=Party.objects.all()
    )'''

    class Meta:
        model = PartyRelationship
        fields = [
            "id",
            "party",
            "target_party",
            "role",
            "start_date",
            "end_date",
            "created_at",
            "updated_at",
            'contact'
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, data):
        '''
        Prevent self-referencing relationships unless explicitly allowed
        '''
        if data["party"] == data["target_party"]:
            raise serializers.ValidationError(
                "A party cannot have a relationship with itself."
            )

        # Optional: validate date logic
        if data.get("end_date") and data["end_date"] < data["start_date"]:
            raise serializers.ValidationError(
                "end_date cannot be before start_date."
            )

        return data
    
def get_relationship_role_model():
    return apps.get_model("kyc", "RelationshipRole")
    
class RelationshipInputSerializer(serializers.Serializer):
    direction = serializers.ChoiceField(choices=["in", "out"])
    party = PartyInputField()
    role = serializers.PrimaryKeyRelatedField(
        queryset=get_relationship_role_model().objects.all()
    )
    start_date = serializers.DateField()
    end_date = serializers.DateField(required=False, allow_null=True)
    contact = serializers.BooleanField(required=False, default=False)

    def get_expanded_roles(self, role):
        Role = get_relationship_role_model()

        if "&" not in role.label:
            return [role]

        role_labels = [
            label.strip()
            for label in role.label.split("&")
        ]

        if len(role_labels) < 2:
            return [role]

        roles = list(
            Role.objects.filter(
                label__in=role_labels
            )
        )

        # Only expand if both roles exist
        if len(roles) != 2:
            return [role]

        # Preserve the order in which the roles appear in the label
        role_map = {r.label: r for r in roles}

        return [role_map[label] for label in role_labels]

class PartyGraphSerializer(serializers.Serializer):
    party = PartyInputField()
    relationships = RelationshipInputSerializer(many=True)

    def create(self, validated_data):
        with transaction.atomic():
            main_party = validated_data["party"]
            relationships_data = validated_data.get("relationships", [])

            created_relationships = []

            for rel in relationships_data:
                other_party = rel["party"]

                if rel["direction"] == "out":
                    party = main_party
                    target_party = other_party
                else:
                    party = other_party
                    target_party = main_party

                relationship_roles = (
                    self.fields["relationships"].child.get_expanded_roles(
                        rel["role"]
                    )
                )

                for role in relationship_roles:
                    relationship = PartyRelationship.objects.create(
                        party=party,
                        target_party=target_party,
                        role=role,
                        start_date=rel["start_date"],
                        end_date=rel.get("end_date"),
                        contact=rel.get("contact")
                    )

                    created_relationships.append(relationship)

            return {
                "party": main_party,
                "relationships": created_relationships
            }

    

class PartyGraphResponseSerializer(serializers.Serializer):
    party = PartySerializer()
    relationships = PartyRelationshipSerializer(many=True)
    

# Party MetaData

# Read
class PartyRelationshipCodeSerializer(serializers.ModelSerializer):
    class Meta:
        model = PartyRelationshipCode
        fields = ["id", "code", "label", "description"]


# Read only
class PartyRelationshipMetadataCodeSerializer(serializers.ModelSerializer):
    code = PartyRelationshipCodeSerializer(read_only=True)

    class Meta:
        model = PartyRelationshipMetadataCode
        fields = ["id", "code"]

# Read only
class PartyRelationshipMetadataSerializer(serializers.ModelSerializer):
    codes = PartyRelationshipMetadataCodeSerializer(many=True, read_only=True)

    class Meta:
        model = PartyRelationshipMetadata
        fields = ["id", "relationship", "details", "codes", "share_percentage", "voting_rights_percentage"]

# Write serializer
class PartyRelationshipMetadataWriteSerializer(serializers.ModelSerializer):
    code_ids = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True,
        required=False
    )

    codes = PartyRelationshipMetadataCodeSerializer(many=True, read_only=True)

    class Meta:
        model = PartyRelationshipMetadata
        fields = ["id", "relationship", "details", "codes", "code_ids", "share_percentage", "voting_rights_percentage"]

    def validate_code_ids(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError("Duplicate code IDs are not allowed.")

        existing = set(
            PartyRelationshipCode.objects.filter(id__in=value)
            .values_list("id", flat=True)
        )

        missing = set(value) - existing
        if missing:
            raise serializers.ValidationError(f"Invalid code IDs: {missing}")

        return value

    def validate(self, attrs):
        relationship = attrs.get("relationship")

        if self.instance is None and relationship:
            if PartyRelationshipMetadata.objects.filter(relationship=relationship).exists():
                raise serializers.ValidationError(
                    {"relationship": "Metadata already exists for this relationship."}
                )

        return attrs

    @transaction.atomic
    def create(self, validated_data):
        code_ids = validated_data.pop("code_ids", [])

        metadata = PartyRelationshipMetadata.objects.create(**validated_data)

        self._set_codes(metadata, code_ids)

        return metadata

    @transaction.atomic
    def update(self, instance, validated_data):
        code_ids = validated_data.pop("code_ids", None)

        instance.details = validated_data.get("details", instance.details)
        instance.save()

        if code_ids is not None:
            self._set_codes(instance, code_ids)

        return instance

    def _set_codes(self, metadata, code_ids):
        # Remove existing codes
        PartyRelationshipMetadataCode.objects.filter(
            metadata=metadata
        ).delete()

        # Add new ones
        objs = [
            PartyRelationshipMetadataCode(
                metadata=metadata,
                code_id=code_id
            )
            for code_id in code_ids
        ]

        PartyRelationshipMetadataCode.objects.bulk_create(objs)

