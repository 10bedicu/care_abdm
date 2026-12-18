from uuid import uuid4

from django.db import models

from abdm.models.base import HealthInformationType
from abdm.models.transaction import Transaction, TransactionStatus, TransactionType
from care.utils.models.base import BaseModel


class CareContextStatus(models.TextChoices):
    PENDING = "pending"
    REQUESTED = "requested"
    LINKED = "linked"
    FAILED = "failed"


class CareContextVia(models.TextChoices):
    HIP_INITIATED = "hip_initiated"
    USER_INITIATED = "user_initiated"
    CONSENT_ARTEFACT = "consent_artefact"


class CareContextChange(models.TextChoices):
    """Why the ledger changed, where the change is not a link request of its own.
    The reason of an ``UPDATE_CARE_CONTEXT`` transaction."""

    # taken into the ledger to be linked, or taken over after it failed
    QUEUED = "queued"
    # a failed or unanswered link request made pending again
    REQUEUED = "requeued"
    # failed because the auth it waited under was invalidated
    AUTH_INVALIDATED = "auth_invalidated"
    # dropped because its record is gone or no longer shareable
    RECORD_REMOVED = "record_removed"
    # ABDM told that a linked care context gained records
    RECORDS_ADDED = "records_added"
    # ABDM told that a linked care context is another record type now
    RECORD_TYPE_CHANGED = "record_type_changed"


class CareContext(BaseModel):
    """Ledger of the care contexts linked, or being linked, at a health facility."""

    health_facility = models.ForeignKey("abdm.HealthFacility", on_delete=models.PROTECT)
    patient = models.ForeignKey("emr.Patient", on_delete=models.PROTECT)
    abha_address = models.CharField(max_length=255)
    abha_auth = models.ForeignKey(
        "abdm.AbhaAuth",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="care_contexts",
    )

    reference = models.CharField(max_length=255)
    hi_type = models.CharField(max_length=50, choices=HealthInformationType.choices)

    status = models.CharField(
        max_length=20,
        choices=CareContextStatus.choices,
        default=CareContextStatus.PENDING,
    )
    via = models.CharField(
        max_length=20,
        choices=CareContextVia.choices,
        default=CareContextVia.HIP_INITIATED,
    )
    # REQUEST-ID of the link call, matched by the on_carecontext callback
    request_id = models.CharField(max_length=100, null=True, blank=True, db_index=True)
    legacy = models.BooleanField(default=False)

    # every transaction the care context was sent in, or changed by
    transactions = models.ManyToManyField(
        "abdm.Transaction",
        through="abdm.CareContextTransaction",
        related_name="care_contexts",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["health_facility", "abha_address", "reference"],
                name="abdm_carecontext_unique_link",
            )
        ]

    def __str__(self):
        return f"{self.reference} {self.status}"


class CareContextTransaction(BaseModel):
    """A transaction a care context was sent in, or changed by."""

    care_context = models.ForeignKey(CareContext, on_delete=models.CASCADE)
    transaction = models.ForeignKey("abdm.Transaction", on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["care_context", "transaction"],
                name="abdm_carecontexttransaction_unique",
            )
        ]

    def __str__(self):
        return f"{self.care_context_id} {self.transaction_id}"


def attach_transaction(transaction: Transaction, care_context_ids):
    """Note that care contexts were sent in, or changed by, a transaction."""
    CareContextTransaction.objects.bulk_create(
        [
            CareContextTransaction(
                care_context_id=care_context_id, transaction=transaction
            )
            for care_context_id in dict.fromkeys(care_context_ids)
        ],
        ignore_conflicts=True,
    )


def record_ledger_change(
    care_context_ids,
    reason: CareContextChange,
    *,
    user=None,
    reference_id: str | None = None,
    status: TransactionStatus = TransactionStatus.COMPLETED,
) -> Transaction | None:
    """Write the transaction of a change to the ledger that no link request made.

    ``reference_id`` is the REQUEST-ID of the call to ABDM the change was made
    with, where there was one. Nothing is written when no care context changed.
    """
    care_context_ids = list(care_context_ids)
    if not care_context_ids:
        return None

    transaction = Transaction.objects.create(
        reference_id=reference_id or str(uuid4()),
        type=TransactionType.UPDATE_CARE_CONTEXT,
        status=status,
        meta_data={"reason": str(reason)},
        created_by=user,
    )
    attach_transaction(transaction, care_context_ids)
    return transaction
