from django.db import models
from jsonschema import validate

from abdm.models.json_schema.transaction import (
    CREATE_ABHA_ADDRESS,
    CREATE_OR_LINK_ABHA_NUMBER,
    EXCHANGE_DATA,
    LINK_CARE_CONTEXT,
    SCAN_AND_PAY,
    SCAN_AND_SHARE,
    UPDATE_CARE_CONTEXT,
)
from care.users.models import User
from care.utils.models.base import BaseModel


class TransactionType(models.IntegerChoices):
    CREATE_OR_LINK_ABHA_NUMBER = 1
    CREATE_ABHA_ADDRESS = 2
    SCAN_AND_SHARE = 3
    LINK_CARE_CONTEXT = 4
    EXCHANGE_DATA = 5
    ACCESS_DATA = 6  # tracks internal data access within care
    SCAN_AND_PAY = 7
    # a change to the care context ledger that is not a link request of its own
    UPDATE_CARE_CONTEXT = 8

class TransactionStatus(models.IntegerChoices):
    INITIATED = 1
    COMPLETED = 2
    FAILED = 3
    CANCELLED = 4

class Transaction(BaseModel):
    reference_id = models.CharField(
        max_length=100, null=False, blank=False, db_index=True
    )  # unique id to reference the transaction (request_id / transaction_id from ABDM)

    type = models.SmallIntegerField(
        choices=TransactionType.choices, null=False, blank=False
    )
    status = models.SmallIntegerField(
        choices=TransactionStatus.choices,
        default=TransactionStatus.COMPLETED,
        null=False,
        blank=False,
    )
    meta_data = models.JSONField(null=True, blank=True)

    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)

    def _validate_meta_data(self):
        if self.type == TransactionType.CREATE_OR_LINK_ABHA_NUMBER:
            validate(instance=self.meta_data, schema=CREATE_OR_LINK_ABHA_NUMBER)
        elif self.type == TransactionType.CREATE_ABHA_ADDRESS:
            validate(instance=self.meta_data, schema=CREATE_ABHA_ADDRESS)
        elif self.type == TransactionType.SCAN_AND_SHARE:
            validate(instance=self.meta_data, schema=SCAN_AND_SHARE)
        elif self.type == TransactionType.LINK_CARE_CONTEXT:
            validate(instance=self.meta_data, schema=LINK_CARE_CONTEXT)
        elif self.type == TransactionType.EXCHANGE_DATA:
            validate(instance=self.meta_data, schema=EXCHANGE_DATA)
        elif self.type == TransactionType.SCAN_AND_PAY:
            validate(instance=self.meta_data, schema=SCAN_AND_PAY)
        elif self.type == TransactionType.UPDATE_CARE_CONTEXT:
            validate(instance=self.meta_data, schema=UPDATE_CARE_CONTEXT)

    def save(self, *args, **kwargs):
        self._validate_meta_data()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Transaction: {TransactionType(self.type).label} - {self.reference_id}"
