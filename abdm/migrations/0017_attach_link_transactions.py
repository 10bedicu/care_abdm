"""Attaches each care context of the ledger to the link request it was last sent
in: the ``LINK_CARE_CONTEXT`` transaction whose ``reference_id`` is its
``request_id``. The requests it was sent in before that one are not kept on the
row, so they are not attached.

Kept apart from the schema migration so that the index it builds on
``Transaction`` is not held back by this walk of the ledger.
"""

from django.db import migrations

BATCH_SIZE = 1000

LINK_CARE_CONTEXT = 4


def forwards(apps, schema_editor):
    CareContext = apps.get_model("abdm", "CareContext")
    CareContextTransaction = apps.get_model("abdm", "CareContextTransaction")
    Transaction = apps.get_model("abdm", "Transaction")

    last_pk = 0
    while True:
        batch = list(
            CareContext.objects.filter(pk__gt=last_pk, request_id__isnull=False)
            .exclude(request_id="")
            .order_by("pk")
            .values_list("pk", "request_id")[:BATCH_SIZE]
        )
        if not batch:
            return
        last_pk = batch[-1][0]

        transactions = {}
        # historical models have no soft-delete manager
        for pk, reference_id in Transaction.objects.filter(
            type=LINK_CARE_CONTEXT,
            deleted=False,
            reference_id__in={request_id for _, request_id in batch},
        ).values_list("pk", "reference_id"):
            transactions.setdefault(reference_id, []).append(pk)

        CareContextTransaction.objects.bulk_create(
            [
                CareContextTransaction(
                    care_context_id=care_context_id, transaction_id=transaction_id
                )
                for care_context_id, request_id in batch
                for transaction_id in transactions.get(request_id, [])
            ],
            ignore_conflicts=True,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("abdm", "0016_carecontext_transactions"),
    ]

    operations = [
        migrations.RunPython(forwards, reverse_code=migrations.RunPython.noop),
    ]
