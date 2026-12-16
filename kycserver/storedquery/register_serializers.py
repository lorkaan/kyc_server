from .registry import SerializerRegistry

# Import all query serializers here.
from party.query_serializers import (
    PartyQuerySerializer,
    PartyRelationshipQuerySerializer,
)

from kyc.query_serializers import (
    KYCRecordQuerySerializer,
)


SerializerRegistry.register("party")(PartyQuerySerializer)

SerializerRegistry.register("party_relationship")(
    PartyRelationshipQuerySerializer
)

SerializerRegistry.register("kyc_record")(
    KYCRecordQuerySerializer
)