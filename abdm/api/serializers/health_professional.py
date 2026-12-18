from rest_framework import serializers

from abdm.models import HealthProfessional


class HealthProfessionalSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="external_id", read_only=True)

    class Meta:
        model = HealthProfessional
        exclude = ("deleted",)

    def validate_hp_id(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("An HPR id is required")
        return value
