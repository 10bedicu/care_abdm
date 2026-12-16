from datetime import timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

from abdm.models import (
    AbhaAuth,
    CareContext,
    CareContextStatus,
    CareContextVia,
    HealthInformationType,
    Transaction,
    TransactionStatus,
    TransactionType,
)
from abdm.service.helper import ABDMAPIException
from abdm.service.linking import _send_lock
from abdm.service.v3.gateway import (
    GatewayService,
    _care_context_belongs_to_consent,
    _care_context_fhir_bundle,
)
from django.utils import timezone
from model_bakery import baker

from care.emr.models.file_upload import FileUpload
from care.emr.models.immunisation import Immunization
from care.emr.models.medication_request import (
    MedicationRequest,
    MedicationRequestPrescription,
)
from care.emr.resources.encounter.constants import ClassChoices, StatusChoices
from care.emr.resources.immunisation.immunization import ImmunizationStatus
from care.emr.resources.medication.request.spec import MedicationRequestStatus
from care.utils.tests.base import CareAPITestBase
from care.utils.time_util import care_now

GOOD = "v2::encounter::good"
BAD = "v2::invoice::bad"
OPTED_OUT = {"abdm": {"link_records": False}}


PUBLIC_ADDRESS = [(2, 1, 6, "", ("93.184.215.14", 443))]


class HealthInformationTransferTests(CareAPITestBase):
    def setUp(self):
        super().setUp()
        resolver = patch(
            "abdm.utils.push_url.socket.getaddrinfo", return_value=PUBLIC_ADDRESS
        )
        resolver.start()
        self.addCleanup(resolver.stop)
        self.last_month = {
            "from": care_now() - timedelta(days=30),
            "to": care_now() + timedelta(days=1),
        }
        self.consent = baker.prepare(
            "abdm.ConsentArtefact",
            care_contexts=[
                {"patientReference": "p", "careContextReference": GOOD},
                {"patientReference": "p", "careContextReference": BAD},
            ],
            hi_types=[
                HealthInformationType.OP_CONSULTATION,
                HealthInformationType.INVOICE,
            ],
        )

    def transfer(self, build, check_ownership=False, pushed=True, transaction_id="txn"):
        bundle = MagicMock()
        bundle.json.return_value = "{}"
        cipher = MagicMock(key_to_share="key", internal_nonce="nonce")
        cipher.encrypt.return_value = {"data": "encrypted"}

        def fake_build(care_context, consent, date_range):
            self.assertIs(date_range, self.last_month)
            return build(care_context["careContextReference"], bundle)

        with (
            patch("abdm.service.v3.gateway.Cipher", return_value=cipher) as cipher_class,
            patch("abdm.service.v3.gateway.Request") as request,
            patch("abdm.service.v3.gateway.requests.post") as post,
            patch(
                "abdm.service.v3.gateway._care_context_fhir_bundle",
                side_effect=fake_build,
            ),
            patch(
                "abdm.service.v3.gateway._care_context_belongs_to_consent",
                **(
                    {"wraps": _care_context_belongs_to_consent}
                    if check_ownership
                    else {"return_value": True}
                ),
            ),
        ):
            request.return_value.auth_header.return_value = {}
            post.return_value.ok = pushed
            post.return_value.text = "The HIU did not take it"
            self.post = post
            self.cipher_class = cipher_class
            result = GatewayService.data_flow__health_information__transfer(
                {
                    "transaction_id": transaction_id,
                    "consent": self.consent,
                    "date_range": self.last_month,
                    "url": "https://hiu.example/push",
                    "key_material__crypto_algorithm": "ECDH",
                    "key_material__curve": "Curve25519",
                    "key_material__public_key": "pub",
                    "key_material__nonce": "nonce",
                }
            )
        return result, [
            entry
            for call in post.call_args_list
            for entry in call.kwargs["json"]["entries"]
        ]

    def test_each_record_goes_in_its_own_page_under_its_own_key(self):
        self.transfer(lambda reference, bundle: bundle)

        pages = [call.kwargs["json"] for call in self.post.call_args_list]
        self.assertEqual([page["pageNumber"] for page in pages], [1, 2])
        self.assertEqual({page["pageCount"] for page in pages}, {2})
        self.assertEqual([len(page["entries"]) for page in pages], [1, 1])
        self.assertEqual(self.cipher_class.call_count, 2)

    def test_push_url_on_a_private_network_is_refused(self):
        with (
            patch(
                "abdm.utils.push_url.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("10.0.0.5", 443))],
            ),
            patch("abdm.service.v3.gateway.requests.post") as post,
            self.assertRaises(ABDMAPIException),
        ):
            GatewayService.data_flow__health_information__transfer(
                {
                    "transaction_id": str(uuid4()),
                    "consent": self.consent,
                    "date_range": self.last_month,
                    "url": "https://hiu.example/push",
                }
            )
        post.assert_not_called()

    def test_failing_care_context_does_not_abort_transfer(self):
        def build(reference, bundle):
            if reference == BAD:
                raise RuntimeError
            return bundle

        result, entries = self.transfer(build)

        self.assertEqual([entry["careContextReference"] for entry in entries], [GOOD])
        self.assertEqual(result["errored_care_context_references"], [BAD])
        self.assertEqual(result["skipped_care_context_references"], [])

    def test_care_context_without_data_is_reported_as_skipped(self):
        result, entries = self.transfer(
            lambda reference, bundle: bundle if reference == GOOD else None
        )

        self.assertEqual([entry["careContextReference"] for entry in entries], [GOOD])
        self.assertEqual(result["errored_care_context_references"], [])
        self.assertEqual(result["skipped_care_context_references"], [BAD])

    def test_transfer_fails_when_no_care_context_could_be_built(self):
        def build(reference, bundle):
            raise RuntimeError

        with self.assertRaises(ABDMAPIException):
            self.transfer(build)
        self.post.assert_not_called()

    def test_transfer_fails_when_there_is_nothing_to_send(self):
        with self.assertRaises(ABDMAPIException):
            self.transfer(lambda reference, bundle: None)
        self.post.assert_not_called()

    def test_only_records_of_the_consent_patient_at_its_facility_are_shared(self):
        user = self.create_super_user()
        facility = self.create_facility(user)
        health_facility = baker.make(
            "abdm.HealthFacility", facility=facility, hf_id="HIP_A"
        )
        organization = self.create_facility_organization(facility)
        patient = self.create_patient()
        other_patient = self.create_patient()

        def care_context(
            encounter_patient=patient, at=facility, named=patient, **kwargs
        ):
            encounter = self.create_encounter(
                encounter_patient, at, organization, **kwargs
            )
            return {
                "patientReference": str(named.external_id),
                "careContextReference": f"v2::encounter::{encounter.external_id}",
            }

        def link(care_context, abha_address, **kwargs):
            baker.make(
                "abdm.CareContext",
                health_facility=health_facility,
                patient=patient,
                abha_address=abha_address,
                reference=care_context["careContextReference"],
                hi_type=HealthInformationType.OP_CONSULTATION,
                **kwargs,
            )

        own, linked, backfilled = care_context(), care_context(), care_context()
        link(linked, "ravi@sbx")
        link(linked, "second@sbx")
        # a backfilled link carries whatever address was stored at the time
        link(backfilled, "overwritten@sbx", legacy=True)

        linked_to_another_address = care_context()
        link(linked_to_another_address, "second@sbx")
        refused = [
            care_context(encounter_patient=other_patient),
            care_context(encounter_patient=other_patient, named=other_patient),
            care_context(at=self.create_facility(user)),
            care_context(extensions=OPTED_OUT),
            linked_to_another_address,
            {"patientReference": str(patient.external_id), "careContextReference": BAD},
        ]

        self.consent = baker.make(
            "abdm.ConsentArtefact",
            health_facility=health_facility,
            patient=patient,
            abha_address="ravi@sbx",
            care_contexts=[own, linked, backfilled, *refused],
            hi_types=[HealthInformationType.OP_CONSULTATION],
        )

        result, entries = self.transfer(
            lambda reference, bundle: bundle, check_ownership=True
        )

        self.assertEqual(
            [entry["careContextReference"] for entry in entries],
            [c["careContextReference"] for c in (own, linked, backfilled)],
        )
        self.assertEqual(
            result["errored_care_context_references"],
            [c["careContextReference"] for c in refused],
        )

    def patient_at_a_health_facility(self):
        user = self.create_super_user()
        self.facility = self.create_facility(user)
        self.health_facility = baker.make(
            "abdm.HealthFacility", facility=self.facility, hf_id="HIP_A"
        )
        self.organization = self.create_facility_organization(self.facility)
        self.patient = self.create_patient()

    def record(self, **kwargs):
        encounter = self.create_encounter(
            self.patient,
            self.facility,
            self.organization,
            **{"encounter_class": ClassChoices.amb.value, **kwargs},
        )
        return {
            "patientReference": str(self.patient.external_id),
            "careContextReference": f"v2::encounter::{encounter.external_id}",
        }

    def link(self, care_context, abha_address, **kwargs):
        return baker.make(
            CareContext,
            health_facility=self.health_facility,
            patient=self.patient,
            abha_address=abha_address,
            reference=care_context["careContextReference"],
            hi_type=HealthInformationType.OP_CONSULTATION,
            **kwargs,
        )

    def links(self, care_context):
        return CareContext.objects.filter(
            reference=care_context["careContextReference"]
        )

    def share(self, abha_address, *care_contexts, without_data=(), **transfer):
        """Transfer the records of a consent granted from an ABHA address."""
        self.consent = baker.make(
            "abdm.ConsentArtefact",
            health_facility=self.health_facility,
            patient=self.patient,
            abha_address=abha_address,
            care_contexts=list(care_contexts),
            hi_types=[HealthInformationType.OP_CONSULTATION],
        )
        empty = {care_context["careContextReference"] for care_context in without_data}
        result, entries = self.transfer(
            lambda reference, bundle: None if reference in empty else bundle,
            check_ownership=True,
            **transfer,
        )
        return result, [entry["careContextReference"] for entry in entries]

    def exchange(self):
        """The transaction of the one transfer made."""
        return Transaction.objects.get(type=TransactionType.EXCHANGE_DATA)

    def trail(self, care_context):
        """The transactions the ledger rows of a care context are attached to,
        oldest first."""
        return list(
            Transaction.objects.filter(
                care_contexts__reference=care_context["careContextReference"]
            ).order_by("carecontexttransaction__id")
        )

    def test_record_shared_without_a_link_in_the_ledger_is_recorded_as_linked(self):
        self.patient_at_a_health_facility()
        record = self.record()

        self.share("ravi@sbx", record)
        # sharing it again does not record it twice
        self.share("ravi@sbx", record)

        row = self.links(record).get()
        self.assertEqual(row.health_facility, self.health_facility)
        self.assertEqual(row.patient, self.patient)
        self.assertEqual(row.abha_address, "ravi@sbx")
        self.assertEqual(row.hi_type, HealthInformationType.OP_CONSULTATION)
        self.assertEqual(row.status, CareContextStatus.LINKED)
        self.assertEqual(row.via, CareContextVia.CONSENT_ARTEFACT)
        self.assertIsNone(row.abha_auth)
        self.assertFalse(row.legacy)

    def test_record_recorded_from_a_consent_is_kept_to_its_address(self):
        self.patient_at_a_health_facility()
        record, other = self.record(), self.record()
        self.share("ravi@sbx", record)

        result, shared = self.share("second@sbx", record, other)

        self.assertEqual(shared, [other["careContextReference"]])
        self.assertEqual(
            result["errored_care_context_references"],
            [record["careContextReference"]],
        )
        self.assertEqual(
            list(self.links(record).values_list("abha_address", flat=True)),
            ["ravi@sbx"],
        )

    def test_backfilled_link_gives_way_to_the_address_of_a_consent(self):
        self.patient_at_a_health_facility()
        elsewhere, here = self.record(), self.record()
        self.link(elsewhere, "overwritten@sbx", legacy=True)
        self.link(
            here,
            "ravi@sbx",
            legacy=True,
            status=CareContextStatus.PENDING,
            request_id="before-the-ledger",
        )

        self.share("ravi@sbx", elsewhere, here)

        self.assertEqual(
            sorted(self.links(elsewhere).values_list("abha_address", "legacy")),
            [("overwritten@sbx", True), ("ravi@sbx", False)],
        )
        row = self.links(here).get()
        self.assertEqual(row.status, CareContextStatus.LINKED)
        self.assertEqual(row.via, CareContextVia.CONSENT_ARTEFACT)
        self.assertIsNone(row.request_id)
        self.assertFalse(row.legacy)

    def test_link_that_was_dropped_is_recorded_again(self):
        self.patient_at_a_health_facility()
        record = self.record()
        self.link(record, "ravi@sbx", deleted=True)

        self.share("ravi@sbx", record)

        row = self.links(record).get()
        self.assertEqual(row.status, CareContextStatus.LINKED)
        self.assertEqual(row.via, CareContextVia.CONSENT_ARTEFACT)

    def test_link_in_the_ledger_is_left_as_it_is(self):
        self.patient_at_a_health_facility()
        record = self.record()
        self.link(
            record, "ravi@sbx", status=CareContextStatus.LINKED, request_id="sent"
        )

        _, shared = self.share("ravi@sbx", record)

        self.assertEqual(shared, [record["careContextReference"]])
        row = self.links(record).get()
        self.assertEqual(row.status, CareContextStatus.LINKED)
        self.assertEqual(row.via, CareContextVia.HIP_INITIATED)
        self.assertEqual(row.request_id, "sent")

    def test_link_not_yet_settled_is_linked_when_a_consent_names_it(self):
        self.patient_at_a_health_facility()
        link_request = baker.make(
            Transaction,
            reference_id="sent",
            type=TransactionType.LINK_CARE_CONTEXT,
            status=TransactionStatus.INITIATED,
            meta_data={"type": "hip_initiated_linking", "care_contexts": []},
        )
        waiting, requested, failed = self.record(), self.record(), self.record()
        self.link(waiting, "ravi@sbx", status=CareContextStatus.PENDING)
        self.link(
            requested, "ravi@sbx", status=CareContextStatus.REQUESTED, request_id="sent"
        )
        # the other care context of its request is not waiting on it any more
        self.link(
            self.record(),
            "ravi@sbx",
            status=CareContextStatus.FAILED,
            request_id="refused",
        )
        self.link(
            failed, "ravi@sbx", status=CareContextStatus.FAILED, request_id="refused"
        )

        self.share("ravi@sbx", waiting, requested, failed)

        for record in (waiting, requested, failed):
            with self.subTest(record=record):
                row = self.links(record).get()
                self.assertEqual(row.status, CareContextStatus.LINKED)
                # it is the link that was asked for from here, now known to be held
                self.assertEqual(row.via, CareContextVia.HIP_INITIATED)
                self.assertEqual(self.trail(record), [self.exchange()])
        self.assertEqual(self.links(requested).get().request_id, "sent")
        # the link request is left to its own callback
        link_request.refresh_from_db()
        self.assertEqual(link_request.status, TransactionStatus.INITIATED)

    def test_link_is_not_settled_while_others_wait_on_its_request(self):
        self.patient_at_a_health_facility()
        record, other = self.record(), self.record()
        for care_context in (record, other):
            self.link(
                care_context,
                "ravi@sbx",
                status=CareContextStatus.REQUESTED,
                request_id="sent together",
            )

        _, shared = self.share("ravi@sbx", record)

        self.assertEqual(shared, [record["careContextReference"]])
        self.assertEqual(self.links(record).get().status, CareContextStatus.REQUESTED)
        self.assertEqual(self.links(other).get().status, CareContextStatus.REQUESTED)

        # once the other is answered for, nothing is read off the request any more
        self.links(other).update(status=CareContextStatus.LINKED)
        self.share("ravi@sbx", record)

        self.assertEqual(self.links(record).get().status, CareContextStatus.LINKED)

    def test_link_is_not_settled_while_its_care_contexts_are_being_sent(self):
        self.patient_at_a_health_facility()
        auth = baker.make(
            AbhaAuth, health_facility=self.health_facility, abha_address="ravi@sbx"
        )
        record = self.record()
        self.link(
            record, "ravi@sbx", status=CareContextStatus.PENDING, abha_auth=auth
        )
        sending = _send_lock(auth.pk)
        sending.acquire()
        self.addCleanup(sending.release)

        _, shared = self.share("ravi@sbx", record)

        self.assertEqual(shared, [record["careContextReference"]])
        self.assertEqual(self.links(record).get().status, CareContextStatus.PENDING)

        sending.release()
        self.share("ravi@sbx", record)

        self.assertEqual(self.links(record).get().status, CareContextStatus.LINKED)
        # and the lock is given back for the care contexts to be sent
        with _send_lock(auth.pk):
            pass

    def test_transfer_is_one_transaction_from_before_a_record_is_read(self):
        self.patient_at_a_health_facility()
        record = self.record()
        self.consent = baker.make(
            "abdm.ConsentArtefact",
            health_facility=self.health_facility,
            patient=self.patient,
            abha_address="ravi@sbx",
            care_contexts=[record],
            hi_types=[HealthInformationType.OP_CONSULTATION],
        )
        seen = []

        def build(reference, bundle):
            seen.append(self.exchange().status)
            return bundle

        self.transfer(build, check_ownership=True)

        exchange = self.exchange()
        self.assertEqual(seen, [TransactionStatus.INITIATED])
        self.assertEqual(exchange.reference_id, "txn")
        self.assertEqual(exchange.status, TransactionStatus.COMPLETED)
        self.assertEqual(
            exchange.meta_data,
            {"consent_artefact": str(self.consent.external_id), "is_incoming": False},
        )

        # asked for again under the same id, it goes on under the same transaction
        with self.assertRaises(ABDMAPIException):
            self.transfer(build, check_ownership=True, pushed=False)
        self.assertEqual(self.exchange().status, TransactionStatus.FAILED)
        self.assertEqual(seen[-1], TransactionStatus.INITIATED)

        self.transfer(build, check_ownership=True)
        self.assertEqual(self.exchange().status, TransactionStatus.COMPLETED)

    def test_transfer_that_sends_nothing_is_a_failed_transaction(self):
        self.patient_at_a_health_facility()
        record = self.record()

        with self.assertRaises(ABDMAPIException):
            self.share("ravi@sbx", record, without_data=[record])

        self.post.assert_not_called()
        exchange = self.exchange()
        self.assertEqual(exchange.status, TransactionStatus.FAILED)
        # the link was recorded as the consent named it, and says so
        self.assertEqual(self.links(record).get().status, CareContextStatus.LINKED)
        self.assertEqual(self.trail(record), [exchange])

    def test_transfer_of_data_that_was_received_is_another_transaction(self):
        self.patient_at_a_health_facility()
        received = baker.make(
            Transaction,
            reference_id="txn",
            type=TransactionType.EXCHANGE_DATA,
            meta_data={"consent_artefact": str(uuid4()), "is_incoming": True},
        )

        self.share("ravi@sbx", self.record())

        sent = Transaction.objects.exclude(pk=received.pk).get()
        self.assertEqual(sent.meta_data["is_incoming"], False)
        received.refresh_from_db()
        self.assertEqual(received.status, TransactionStatus.COMPLETED)
        self.assertFalse(received.care_contexts.exists())

    def test_transfer_points_at_the_care_contexts_it_shares(self):
        self.patient_at_a_health_facility()
        recorded, linked, without_data, refused = (self.record() for _ in range(4))
        self.link(linked, "ravi@sbx", status=CareContextStatus.LINKED)
        self.link(linked, "second@sbx", status=CareContextStatus.LINKED)
        self.link(without_data, "ravi@sbx", status=CareContextStatus.LINKED)
        self.link(refused, "second@sbx", status=CareContextStatus.LINKED)

        self.share(
            "ravi@sbx",
            recorded,
            linked,
            without_data,
            refused,
            without_data=[without_data],
        )

        exchange = self.exchange()
        self.assertEqual(
            set(exchange.care_contexts.values_list("reference", "abha_address")),
            {
                (recorded["careContextReference"], "ravi@sbx"),
                (linked["careContextReference"], "ravi@sbx"),
            },
        )

        # shared again, a care context points at each transfer once, whether or
        # not the HIU took it
        for _ in range(2):
            self.share("ravi@sbx", linked, transaction_id="again")
        with self.assertRaises(ABDMAPIException):
            self.share("ravi@sbx", linked, transaction_id="refused", pushed=False)

        self.assertEqual(
            [(shared.reference_id, shared.status) for shared in self.trail(linked)],
            [
                ("txn", TransactionStatus.COMPLETED),
                ("again", TransactionStatus.COMPLETED),
                ("refused", TransactionStatus.FAILED),
            ],
        )

    def test_refused_care_context_is_not_recorded(self):
        self.patient_at_a_health_facility()
        record, opted_out = self.record(), self.record(extensions=OPTED_OUT)

        self.share("ravi@sbx", record, opted_out)

        self.assertTrue(self.links(record).exists())
        self.assertFalse(self.links(opted_out).exists())

    def test_consent_without_an_address_records_nothing(self):
        self.patient_at_a_health_facility()
        record = self.record()

        _, shared = self.share("", record)

        self.assertEqual(shared, [record["careContextReference"]])
        self.assertFalse(self.links(record).exists())

    def test_record_is_shared_when_its_link_cannot_be_recorded(self):
        self.patient_at_a_health_facility()
        record = self.record()

        with patch(
            "abdm.service.linking.record_consented_link", side_effect=RuntimeError
        ):
            _, shared = self.share("ravi@sbx", record)

        self.assertEqual(shared, [record["careContextReference"]])
        self.assertFalse(self.links(record).exists())

    def notify(self, status, errored, notifier_type="HIP", skipped=()):
        with patch.object(GatewayService.request, "post") as post:
            post.return_value.status_code = 202
            GatewayService.data_flow__health_information__notify(
                {
                    "consent": self.consent,
                    "consent_id": "consent",
                    "transaction_id": "txn",
                    "notifier__type": notifier_type,
                    "notifier__id": "hip",
                    "status": status,
                    "hip_id": "hip",
                    "errored_care_context_references": errored,
                    "skipped_care_context_references": list(skipped),
                }
            )
        responses = post.call_args.args[1]["notification"]["statusNotification"][
            "statusResponses"
        ]
        return {
            r["careContextReference"]: (r["hiStatus"], r["description"])
            for r in responses
        }

    def test_notify_reports_errored_care_contexts(self):
        self.assertEqual(
            self.notify("TRANSFERRED", [BAD]),
            {
                GOOD: ("DELIVERED", "TRANSFERRED"),
                BAD: ("ERRORED", "Failed to generate health information"),
            },
        )

    def test_notify_reports_skipped_care_contexts_as_errored(self):
        self.assertEqual(
            self.notify("TRANSFERRED", [], skipped=[BAD]),
            {
                GOOD: ("DELIVERED", "TRANSFERRED"),
                BAD: ("ERRORED", "No health information found"),
            },
        )

    def test_notify_reports_every_care_context_errored_on_failed_session(self):
        self.assertEqual(
            self.notify("FAILED", []),
            {GOOD: ("ERRORED", "FAILED"), BAD: ("ERRORED", "FAILED")},
        )

    def test_hiu_notify_uses_hiu_status_values(self):
        self.assertEqual(
            self.notify("RECEIVED", [], notifier_type="HIU"),
            {GOOD: ("OK", "RECEIVED"), BAD: ("OK", "RECEIVED")},
        )
        self.assertEqual(
            self.notify("FAILED", [], notifier_type="HIU"),
            {GOOD: ("ERRORED", "FAILED"), BAD: ("ERRORED", "FAILED")},
        )

    def encounter_reference(self, **kwargs):
        user = self.create_super_user()
        facility = self.create_facility(user)
        organization = self.create_facility_organization(facility)
        patient = self.create_patient(name="Transfer Patient", gender="female")
        encounter = self.create_encounter(
            patient,
            facility,
            organization,
            **{"encounter_class": ClassChoices.amb.value, **kwargs},
        )
        return {
            "patientReference": str(patient.external_id),
            "careContextReference": f"v2::encounter::{encounter.external_id}",
        }

    def test_bundle_dispatch_builds_requested_types_only(self):
        reference = self.encounter_reference()

        bundle = _care_context_fhir_bundle(reference, self.consent, self.last_month)
        self.assertEqual(bundle.entry[0].resource.resource_type, "Composition")

        self.consent.hi_types = [HealthInformationType.PRESCRIPTION]
        self.assertIsNone(
            _care_context_fhir_bundle(reference, self.consent, self.last_month)
        )

    def test_encounter_is_shared_as_the_record_type_of_its_current_class(self):
        both = [
            HealthInformationType.OP_CONSULTATION,
            HealthInformationType.DISCHARGE_SUMMARY,
        ]
        for encounter_class, hi_type, profile in (
            (ClassChoices.amb, both[0], "OPConsultRecord"),
            (ClassChoices.hh, both[0], "OPConsultRecord"),
            (ClassChoices.imp, both[1], "DischargeSummaryRecord"),
            (ClassChoices.emer, both[1], "DischargeSummaryRecord"),
            (ClassChoices.obsenc, both[1], "DischargeSummaryRecord"),
        ):
            with self.subTest(encounter_class=encounter_class):
                reference = self.encounter_reference(
                    encounter_class=encounter_class.value
                )

                # whichever types the consent allows, the class decides
                self.consent.hi_types = both
                bundle = _care_context_fhir_bundle(
                    reference, self.consent, self.last_month
                )
                composition = bundle.entry[0].resource
                self.assertTrue(composition.meta.profile[0].endswith(profile))
                self.assertEqual(composition.status, "final")

                self.consent.hi_types = [hi_type]
                self.assertIsNotNone(
                    _care_context_fhir_bundle(reference, self.consent, self.last_month)
                )

                # and it is not sent as the other type when only that is allowed
                self.consent.hi_types = [other for other in both if other != hi_type]
                self.assertIsNone(
                    _care_context_fhir_bundle(reference, self.consent, self.last_month)
                )

    def test_encounter_entered_in_error_is_shared_marked_as_such(self):
        for encounter_class, hi_type in (
            (ClassChoices.amb, HealthInformationType.OP_CONSULTATION),
            (ClassChoices.imp, HealthInformationType.DISCHARGE_SUMMARY),
        ):
            with self.subTest(encounter_class=encounter_class):
                reference = self.encounter_reference(
                    encounter_class=encounter_class.value,
                    status=StatusChoices.entered_in_error.value,
                )
                self.consent.hi_types = [hi_type]

                bundle = _care_context_fhir_bundle(
                    reference, self.consent, self.last_month
                )

                composition = bundle.entry[0].resource
                self.assertEqual(composition.status, "entered-in-error")
                # the clinical content stays
                self.assertTrue(composition.section)
                [encounter] = [
                    entry.resource
                    for entry in bundle.entry
                    if entry.resource.resource_type == "Encounter"
                ]
                self.assertEqual(encounter.status, "entered-in-error")

    def test_prescription_leaves_out_requests_of_opted_out_encounters(self):
        user = self.create_super_user()
        facility = self.create_facility(user)
        organization = self.create_facility_organization(facility)
        patient = self.create_patient()
        prescription = baker.make(
            MedicationRequestPrescription,
            patient=patient,
            encounter=self.create_encounter(patient, facility, organization),
        )
        shared, kept_out = (
            baker.make(
                MedicationRequest,
                patient=patient,
                encounter=self.create_encounter(
                    patient, facility, organization, extensions=extensions
                ),
                prescription=prescription,
                status=MedicationRequestStatus.active.value,
                do_not_perform=False,
            )
            for extensions in ({}, OPTED_OUT)
        )
        reference = {
            "patientReference": str(patient.external_id),
            "careContextReference": (
                f"v2::medication_request_prescription::{prescription.external_id}"
            ),
        }
        self.consent.hi_types = [HealthInformationType.PRESCRIPTION]

        with patch("abdm.service.v3.gateway.Fhir") as fhir:
            _care_context_fhir_bundle(reference, self.consent, self.last_month)

            fhir.return_value.create_prescription_record.assert_called_once_with(
                [shared]
            )

            # a prescription on which only opted-out encounters prescribed has nothing
            shared.delete()
            fhir.reset_mock()
            self.assertIsNone(
                _care_context_fhir_bundle(reference, self.consent, self.last_month)
            )
            fhir.return_value.create_prescription_record.assert_not_called()

        self.assertFalse(kept_out.deleted)

    def test_legacy_day_prescription_is_still_shared(self):
        user = self.create_super_user()
        facility = self.create_facility(user)
        organization = self.create_facility_organization(facility)
        patient = self.create_patient()
        shared = baker.make(
            MedicationRequest,
            patient=patient,
            encounter=self.create_encounter(patient, facility, organization),
            status=MedicationRequestStatus.active.value,
            do_not_perform=False,
        )
        reference = {
            "patientReference": str(patient.external_id),
            "careContextReference": (
                f"v2::prescription::{timezone.localtime(shared.created_date).date()}"
            ),
        }
        self.consent.hi_types = [HealthInformationType.PRESCRIPTION]

        with patch("abdm.service.v3.gateway.Fhir") as fhir:
            _care_context_fhir_bundle(reference, self.consent, self.last_month)

            fhir.return_value.create_prescription_record.assert_called_once_with(
                [shared]
            )

    def test_encounter_outside_the_requested_range_is_not_shared(self):
        two_months_ago = care_now() - timedelta(days=60)
        reference = self.encounter_reference(
            period={
                "start": two_months_ago.isoformat(),
                "end": (two_months_ago + timedelta(hours=1)).isoformat(),
            }
        )

        self.assertIsNone(
            _care_context_fhir_bundle(reference, self.consent, self.last_month)
        )
        self.assertIsNotNone(
            _care_context_fhir_bundle(
                reference,
                self.consent,
                {"from": two_months_ago - timedelta(days=1), "to": care_now()},
            )
        )

    def test_ongoing_encounter_overlapping_the_range_is_shared(self):
        reference = self.encounter_reference(
            period={"start": (care_now() - timedelta(days=60)).isoformat()}
        )

        self.assertIsNotNone(
            _care_context_fhir_bundle(reference, self.consent, self.last_month)
        )

    def test_record_created_outside_the_requested_range_is_not_shared(self):
        file_upload = baker.make(FileUpload)
        FileUpload.objects.filter(pk=file_upload.pk).update(
            created_date=care_now() - timedelta(days=60)
        )
        self.consent.hi_types = [HealthInformationType.RECORD_ARTIFACT]

        self.assertIsNone(
            _care_context_fhir_bundle(
                {
                    "patientReference": "p",
                    "careContextReference": f"v2::file_upload::{file_upload.external_id}",
                },
                self.consent,
                self.last_month,
            )
        )

    def test_immunization_is_shared_only_while_it_is_shareable(self):
        user = self.create_super_user()
        facility = self.create_facility(user)
        patient = self.create_patient(name="Vaccine Patient", gender="female")
        encounter = self.create_encounter(
            patient, facility, self.create_facility_organization(facility)
        )
        immunization = baker.make(
            Immunization,
            patient=patient,
            encounter=encounter,
            facility=facility,
            created_by=user,
            status=ImmunizationStatus.completed.value,
            code={"system": "http://snomed.info/sct", "code": "1119305005"},
            primary_source=True,
        )
        reference = {
            "patientReference": str(patient.external_id),
            "careContextReference": f"v2::immunization::{immunization.external_id}",
        }
        self.consent.hi_types = [HealthInformationType.IMMUNIZATION_RECORD]

        bundle = _care_context_fhir_bundle(reference, self.consent, self.last_month)
        self.assertEqual(bundle.entry[0].resource.type.coding[0].code, "41000179103")

        self.consent.hi_types = [HealthInformationType.OP_CONSULTATION]
        self.assertIsNone(
            _care_context_fhir_bundle(reference, self.consent, self.last_month)
        )

        self.consent.hi_types = [HealthInformationType.IMMUNIZATION_RECORD]
        for status in (ImmunizationStatus.draft, ImmunizationStatus.entered_in_error):
            Immunization.objects.filter(pk=immunization.pk).update(status=status.value)
            with self.subTest(status=status):
                self.assertIsNone(
                    _care_context_fhir_bundle(reference, self.consent, self.last_month)
                )
