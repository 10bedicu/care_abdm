from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.mixins import (
    CreateModelMixin,
    RetrieveModelMixin,
    UpdateModelMixin,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.viewsets import GenericViewSet

from abdm.api.serializers.health_professional import HealthProfessionalSerializer
from abdm.models import HealthProfessional
from care.emr.models.organization import FacilityOrganizationUser


def can_manage_health_professional(actor, target) -> bool:
    """The user themselves, a superuser, or someone at the same facility."""
    if actor.is_superuser or actor.pk == target.pk:
        return True
    facility_ids = FacilityOrganizationUser.objects.filter(user=actor).values(
        "organization__facility_id"
    )
    return FacilityOrganizationUser.objects.filter(
        user=target, organization__facility_id__in=facility_ids
    ).exists()


@extend_schema(tags=["ABDM: Health Professional"])
class HealthProfessionalViewSet(
    GenericViewSet,
    CreateModelMixin,
    RetrieveModelMixin,
    UpdateModelMixin,
):
    serializer_class = HealthProfessionalSerializer
    queryset = HealthProfessional.objects.all()
    permission_classes = (IsAuthenticated,)
    lookup_field = "user__external_id"

    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            return self.queryset
        facility_ids = FacilityOrganizationUser.objects.filter(user=user).values(
            "organization__facility_id"
        )
        shared_user_ids = FacilityOrganizationUser.objects.filter(
            organization__facility_id__in=facility_ids
        ).values("user_id")
        return self.queryset.filter(Q(user=user) | Q(user__id__in=shared_user_ids))

    def perform_create(self, serializer):
        target = serializer.validated_data["user"]
        if not can_manage_health_professional(self.request.user, target):
            raise PermissionDenied("You cannot set an HPR id for this user")
        serializer.save()

    def perform_update(self, serializer):
        target = serializer.validated_data.get("user", serializer.instance.user)
        if target.external_id != serializer.instance.user_id:
            raise ValidationError(
                "The health professional is already linked to a user"
            )
        if not can_manage_health_professional(self.request.user, target):
            raise PermissionDenied("You cannot set an HPR id for this user")
        serializer.save()
