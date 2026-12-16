from django.db import models

from care.utils.models.base import BaseModel


class HealthProfessional(BaseModel):
    """A user's HPR id. One row per user, the same shape as HealthFacility."""

    hp_id = models.CharField(max_length=100, unique=True)
    user = models.OneToOneField(
        "users.User",
        on_delete=models.PROTECT,
        to_field="external_id",
        related_name="health_professional",
    )

    def __str__(self):
        return f"{self.hp_id} {self.user}"
