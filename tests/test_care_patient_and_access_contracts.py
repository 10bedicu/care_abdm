from unittest.mock import patch

from abdm.models import (
    AbhaAuth,
    AbhaAuthInvalidationReason,
    AbhaAuthMethod,
    AbhaNumber,
    Transaction,
    TransactionType,
)
from abdm.models.base import HealthInformationType
from abdm.models.consent import ConsentArtefact, ConsentRequest
from abdm.service.abha import abha_number_for_address, latest_valid_auth
from abdm.service.helper import uuid
from abdm.service.v3.callback_handlers.hip import handle_patient_share
from abdm.utils import token as token_utils
from abdm.utils import user as abdm_user
from django.core.exceptions import ValidationError
from model_bakery import baker

from care.emr.models.patient import Patient, PatientIdentifier, PatientIdentifierConfig
from care.emr.models.scheduling.schedule import SchedulableResource
from care.emr.models.scheduling.token import Token, TokenCategory, TokenQueue
from care.emr.resources.patient_identifier.spec import PatientIdentifierStatus
from care.security.permissions.account import AccountPermissions
from care.security.permissions.token import TokenPermissions
from care.utils.lock import ObjectLocked
from tests.test_scan_pay_orders import ORDERS_URL, ScanPayOrderTestBase

FETCH_BY_TOKEN_URL = "/api/abdm/v3/hip/patient/fetch-by-token/"


class CarePatientAndAccessContractTests(ScanPayOrderTestBase):
    def user_with(self, *permissions):
        user = self.create_user()
        role = self.create_role_with_permissions(list(permissions))
        organization = self.create_facility_organization(self.facility)
        self.attach_role_facility_organization_user(organization, user, role)
        return user

    def setUp(self):
        super().setUp()
        abdm_user.ABDM_USER = None
        token_utils.SCAN_AND_SHARE_TOKEN_CATEGORY.clear()

    def share_payload(self, **patient):
        details = {
            "abhaAddress": "newpatient@sbx",
            "abhaNumber": "91987654321098",
            "name": "New Patient",
            "gender": "M",
            "yearOfBirth": 1990,
            "monthOfBirth": 1,
            "dayOfBirth": 15,
            "phoneNumber": "9999999998",
            "address": {
                "line": "1 Road",
                "district": "Ernakulam",
                "state": "Kerala",
                "pinCode": "682001",
            },
        }
        details.update(patient)
        return {
            "metaData": {"hipId": self.health_facility.hf_id, "context": "counter"},
            "profile": {"patient": details},
        }

    @patch("abdm.service.v3.callback_handlers.hip.GatewayService.patient_share__on_share")
    def test_patient_share_creates_a_patient_and_its_default_identifier(self, _gateway):
        PatientIdentifierConfig.objects.create(
            status=PatientIdentifierStatus.active.value,
            facility=None,
            created_by=self.user,
            config={
                "system": "https://care.example/mrn",
                "display": "MRN",
                "default_value": "f'P{patient_count}'",
            },
        )

        with self.captureOnCommitCallbacks(execute=True):
            handle_patient_share(self.share_payload(), {"REQUEST-ID": uuid()})

        abha = abha_number_for_address("newpatient@sbx")
        self.assertEqual(abha.abha_number, "91987654321098")
        self.assertIsNotNone(abha.patient_id)
        auth = AbhaAuth.objects.get(abha_number=abha)
        self.assertEqual(auth.health_facility, self.health_facility)
        self.assertEqual(auth.method, AbhaAuthMethod.SCAN_AND_SHARE)
        patient = Patient.objects.get(id=abha.patient_id)
        self.assertEqual(patient.name, "New Patient")
        self.assertTrue(
            PatientIdentifier.objects.filter(patient=patient, value="P0").exists()
        )

    def share_with_address(self, address):
        with self.captureOnCommitCallbacks(execute=True):
            handle_patient_share(
                self.share_payload(
                    abhaNumber=self.abha_number.abha_number, abhaAddress=address
                ),
                {"REQUEST-ID": uuid()},
            )
        self.abha_number.refresh_from_db()

    @patch("abdm.service.v3.callback_handlers.hip.GatewayService.patient_share__on_share")
    def test_patient_share_with_a_second_address_keeps_the_patient_and_its_consents(
        self, gateway
    ):
        request = baker.make(ConsentRequest, abha_auth=self.abha_auth)
        artefact = baker.make(
            ConsentArtefact,
            consent_request=None,
            health_facility=self.health_facility,
            patient=self.patient,
            abha_address=self.abha_address,
        )

        self.share_with_address("NewAddress@sbx")

        self.assertEqual(AbhaNumber.objects.count(), 1)
        self.assertEqual(self.abha_number.patient, self.patient)
        auth = latest_valid_auth(self.abha_number, self.health_facility)
        self.assertEqual(auth.abha_address, "newaddress@sbx")
        self.assertEqual(auth.method, AbhaAuthMethod.SCAN_AND_SHARE)

        # the earlier auth is history, not overwritten: what hangs off it stays
        self.abha_auth.refresh_from_db()
        self.assertEqual(self.abha_auth.abha_address, self.abha_address)
        self.assertIsNone(self.abha_auth.invalidated_at)
        request.refresh_from_db()
        artefact.refresh_from_db()
        self.assertEqual(request.abha_auth, self.abha_auth)
        self.assertEqual(artefact.abha_address, self.abha_address)

        acknowledgement = gateway.call_args.args[0]["acknowledgement"]
        self.assertEqual(acknowledgement["status"], "SUCCESS")
        self.assertEqual(acknowledgement["abha_address"], "NewAddress@sbx")

    @patch("abdm.service.v3.callback_handlers.hip.GatewayService.patient_share__on_share")
    def test_patient_share_follows_the_number_when_another_record_holds_the_address(
        self, _gateway
    ):
        holder = baker.make(AbhaNumber, abha_number=None)
        held = baker.make(
            AbhaAuth,
            abha_number=holder,
            health_facility=self.health_facility,
            abha_address="held@sbx",
            method=AbhaAuthMethod.SCAN_AND_SHARE,
        )

        self.share_with_address("held@sbx")

        holder.refresh_from_db()
        held.refresh_from_db()
        self.assertIsNone(holder.abha_number)
        self.assertEqual(
            held.invalidation_reason, AbhaAuthInvalidationReason.ADDRESS_MOVED
        )
        self.assertEqual(abha_number_for_address("held@sbx"), self.abha_number)
        self.assertEqual(
            Transaction.objects.filter(
                type=TransactionType.SCAN_AND_SHARE,
                meta_data__abha_number=str(self.abha_number.external_id),
            ).count(),
            1,
        )

    def test_scan_and_share_token_is_created_once_and_can_be_found(self):
        with self.captureOnCommitCallbacks(execute=True):
            first = token_utils.get_or_create_scan_and_share_token(
                self.patient, self.facility
            )
            second = token_utils.get_or_create_scan_and_share_token(
                self.patient, self.facility
            )

        self.assertEqual(first.id, second.id)
        self.assertTrue(
            SchedulableResource.objects.filter(facility=self.facility).exists()
        )
        self.assertTrue(TokenQueue.objects.filter(facility=self.facility).exists())
        self.assertTrue(TokenCategory.objects.filter(facility=self.facility).exists())
        self.assertEqual(Token.objects.filter(patient=self.patient).count(), 1)
        found = token_utils.get_scan_and_share_token_by_token_number(
            first.number, self.facility
        )
        self.assertEqual(found.id, first.id)

    def test_token_lookup_needs_only_token_access_in_the_facility(self):
        with self.captureOnCommitCallbacks(execute=True):
            token = token_utils.get_or_create_scan_and_share_token(
                self.patient, self.facility
            )
        query = {"token": token.number, "facility_id": self.facility.external_id}

        # a patient who has only just shared a profile has no role link to the staff
        self.client.force_authenticate(
            user=self.user_with(TokenPermissions.can_list_token.name)
        )
        found = self.client.get(FETCH_BY_TOKEN_URL, query)

        self.assertEqual(found.status_code, 200, found.data)
        self.assertEqual(found.data["id"], str(self.patient.external_id))

        self.client.force_authenticate(user=self.create_user())
        denied = self.client.get(FETCH_BY_TOKEN_URL, query)
        self.assertEqual(denied.status_code, 404)

    def test_order_list_follows_care_authorization_and_lookup(self):
        order, _invoice, _item = self.make_order()
        allowed = self.user_with(AccountPermissions.can_read_account.name)
        self.client.force_authenticate(user=allowed)

        listed = self.client.get(ORDERS_URL, {"facility": self.facility.external_id})

        self.assertEqual(listed.status_code, 200, listed.data)
        self.assertEqual(listed.data["results"][0]["id"], str(order.external_id))

        self.client.force_authenticate(user=self.create_user())
        denied = self.client.get(ORDERS_URL, {"facility": self.facility.external_id})
        self.assertEqual(denied.status_code, 403)

        missing = self.client.get(ORDERS_URL, {"facility": uuid()})
        self.assertEqual(missing.status_code, 404)

    def test_locked_order_status_check_stays_a_client_error(self):
        order, _invoice, _item = self.make_order()

        def raise_locked(_order):
            raise ObjectLocked()

        self.reconcile = raise_locked
        response = self.post(order, "check-status/")

        self.assertEqual(response.status_code, 423)

    def test_consent_care_contexts_use_the_json_schema_validator(self):
        organization = self.create_facility_organization(self.facility)
        encounter = self.create_encounter(
            self.patient, self.facility, organization
        )
        shared = {
            "abha_auth": self.abha_auth,
            "encounter": encounter,
            "hi_types": [HealthInformationType.OP_CONSULTATION.value],
        }
        valid = ConsentRequest(
            care_contexts=[
                {
                    "patientReference": "patient-1",
                    "careContextReference": "visit-1",
                }
            ],
            **shared,
        )
        valid.full_clean()
        valid.save()
        self.assertEqual(
            ConsentRequest.objects.get(pk=valid.pk).care_contexts[0][
                "patientReference"
            ],
            "patient-1",
        )

        invalid = ConsentRequest(
            care_contexts={"patientReference": "patient-1"},
            **shared,
        )
        with self.assertRaises(ValidationError):
            invalid.full_clean()
