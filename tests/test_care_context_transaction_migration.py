from importlib import import_module
from unittest.mock import patch

from abdm.models import CareContext, Transaction
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from model_bakery import baker

from care.emr.models.patient import Patient
from care.facility.models.facility import Facility
from care.users.models import User

BEFORE = [("abdm", "0015_alter_carecontext_via")]
AFTER = [("abdm", "0017_attach_link_transactions")]
DATA_MIGRATION = "abdm.migrations.0017_attach_link_transactions"

LINK_CARE_CONTEXT, EXCHANGE_DATA = 4, 5


class CareContextTransactionMigrationTests(TransactionTestCase):
    """Runs the backfill forward on a ledger shaped as it was before it."""

    def setUp(self):
        # whatever happens here, the test database is left at the latest migration
        self.addCleanup(self.migrate_to_latest)
        self.old = self.migrate(BEFORE)

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def migrate_to_latest(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def old_model(self, name):
        return self.old.get_model("abdm", name)

    def test_care_contexts_are_attached_to_the_link_request_they_were_sent_in(self):
        # only the plugin is migrated back, so core rows use the current models
        facility = baker.make(Facility, created_by=baker.make(User))
        patient = baker.make(Patient)
        health_facility = self.old_model("HealthFacility").objects.create(
            hf_id="HIP_A", facility_id=facility.external_id
        )

        def care_context(reference, request_id, **kwargs):
            return self.old_model("CareContext").objects.create(
                health_facility_id=health_facility.id,
                patient_id=patient.id,
                abha_address="ravi@sbx",
                reference=reference,
                hi_type="OPConsultation",
                status="linked",
                via="hip_initiated",
                request_id=request_id,
                **kwargs,
            )

        def transaction(reference_id, type=LINK_CARE_CONTEXT, **kwargs):  # noqa: A002
            return self.old_model("Transaction").objects.create(
                reference_id=reference_id, type=type, meta_data={}, **kwargs
            )

        together = transaction("together")
        alone = transaction("alone")
        transaction("exchange", type=EXCHANGE_DATA)
        transaction("dropped", deleted=True)
        transaction("")

        sent_together = [care_context(f"together-{i}", "together") for i in range(3)]
        sent_alone = care_context("alone", "alone")
        dropped_since = care_context("dropped-since", "alone", deleted=True)
        unattached = [
            care_context("never-sent", None),
            care_context("blank", ""),
            care_context("no-transaction", "unknown"),
            care_context("not-a-link-request", "exchange"),
            care_context("transaction-dropped", "dropped"),
        ]

        # small batches, so that the ledger is walked in more than one
        with patch.object(import_module(DATA_MIGRATION), "BATCH_SIZE", 2):
            self.migrate(AFTER)

        def attached_to(row):
            return list(
                Transaction.objects.filter(care_contexts__id=row.id).values_list(
                    "id", flat=True
                )
            )

        for row in sent_together:
            self.assertEqual(attached_to(row), [together.id])
        self.assertEqual(attached_to(sent_alone), [alone.id])
        for row in unattached:
            with self.subTest(reference=row.reference):
                self.assertEqual(attached_to(row), [])

        # the trail of a row that was dropped is kept too
        dropped_row = CareContext._base_manager.get(pk=dropped_since.pk)  # noqa: SLF001
        self.assertEqual(
            list(dropped_row.transactions.values_list("id", flat=True)), [alone.id]
        )
        self.assertEqual(
            Transaction.objects.get(pk=together.id).care_contexts.count(), 3
        )
